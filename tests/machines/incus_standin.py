#!/usr/bin/env python3
# tests/machines/incus_standin.py
# Purpose: A stand-in for the Incus client, for the machines tests on a computer with no Incus
#   daemon: it takes the same argv Haskap gives the pinned client and does on this computer what
#   Incus would do in an instance: "create"/"start"/"delete" keep the instance's state in
#   $HX_INCUS_STANDIN (a folder per instance), "exec" runs the command here with its environment and
#   working folder (a folder of its own when the instance's does not exist here), a proxy device
#   is a relay process from its listen socket to its connect socket, "file pull" copies, and
#   "snapshot" records, and "query" answers what $HX_INCUS_STANDIN/query.json says for each API
#   path (a machine's resources, its project's limits and use). Every argv is appended to
#   $HX_INCUS_STANDIN/log.jsonl, so a test can check exactly what Haskap asked Incus to do. It refuses what Haskap must never ask for: a network
#   device, a privileged instance, a disk device from the host.
# Used by: tests/machines (as the "pinned client", through harness.machines.incus.client).

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

STATE = Path(os.environ.get("HX_INCUS_STANDIN") or "/nonexistent")


def _log(argv):
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / "log.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(argv) + "\n")


def _inst(ref):
    name = ref.split(":", 1)[-1].split("/", 1)[0]
    return STATE / "instances" / name


def _drop_project(args):
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
            continue
        if a == "--project":
            skip = True
            continue
        out.append(a)
    return out


def _relay(listen, connect):
    try:
        os.unlink(listen)
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(listen)
    os.chmod(listen, 0o600)
    srv.listen(16)

    def pipe(a, b):
        try:
            while True:
                data = a.recv(65536)
                if not data:
                    break
                b.sendall(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    while True:
        conn, _ = srv.accept()
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            up.connect(connect)
        except OSError:
            conn.close()
            continue
        threading.Thread(target=pipe, args=(conn, up), daemon=True).start()
        threading.Thread(target=pipe, args=(up, conn), daemon=True).start()


def main(argv):
    if argv[:1] == ["--relay"]:
        _relay(argv[1], argv[2])
        return 0
    _log(argv)
    args = _drop_project(argv)
    cmd = args[0] if args else ""
    if cmd in ("version",):
        print("Client version: 7.0.2\nServer version: stand-in")
        return 0
    if cmd == "query" and (STATE / "query.json").exists():
        # What the machine's Incus answers for each API path ($HX_INCUS_STANDIN/query.json); a
        # path it does not list is refused, as Incus refuses a project-restricted client.
        path = args[1].split(":", 1)[-1]
        answers = json.loads((STATE / "query.json").read_text(encoding="utf-8"))
        if path not in answers:
            print("Error: Forbidden", file=sys.stderr)
            return 1
        print(json.dumps(answers[path]))
        return 0
    if cmd in ("remote", "query"):
        if args[1:2] == ["list"]:
            print("images,https://images.linuxcontainers.org,simplestreams,none,YES,NO,NO")
        return 0
    if cmd == "storage" and args[1:2] == ["list"]:
        print("default,dir,,CREATED")
        return 0
    if cmd == "image" and args[1:2] == ["info"]:
        if (STATE / "images" / args[2].split(":", 1)[-1]).exists():
            print("Fingerprint: stand-in")
            return 0
        print("Error: Image not found", file=sys.stderr)
        return 1
    if cmd == "launch":
        d = _inst(args[2])
        (d / "home").mkdir(parents=True, exist_ok=True)
        (d / "state.json").write_text(json.dumps({"config": [], "devices": {}, "running": True,
                                                  "snapshots": [], "network": True}), encoding="utf-8")
        return 0
    if cmd == "stop":
        return 0
    if cmd == "publish":
        alias = args[args.index("--alias") + 1]
        (STATE / "images").mkdir(parents=True, exist_ok=True)
        # (Its properties as Incus keeps them: the setup's pin, user.haskap.prepare=...)
        pin = next((a.split("=", 1)[1] for a in args if a.startswith("user.haskap.prepare=")), "")
        (STATE / "images" / alias).write_text(pin, encoding="utf-8")
        return 0
    if cmd == "image" and args[1:2] == ["get-property"]:
        # An image this stand-in published says the pin it was given; a machine's (made by its
        # own setup script, which this stand-in does not run) the current setup's.
        made = STATE / "images" / args[2].split(":", 1)[-1]
        if made.exists():
            print(made.read_text(encoding="utf-8"))
        else:
            sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
            from harness.machines import placement

            print(placement.PREPARE_PIN)
        return 0
    if cmd == "create":
        ref = args[2]
        conf = [args[i + 1] for i, a in enumerate(args) if a == "-c"]
        for c in conf:
            if c.startswith("security.privileged=") and c != "security.privileged=false":
                print("Error: a privileged instance was asked for", file=sys.stderr)
                return 1
        d = _inst(ref)
        (d / "home").mkdir(parents=True, exist_ok=True)
        (d / "state.json").write_text(json.dumps({"config": conf, "devices": {},
                                                  "running": False, "snapshots": []}), encoding="utf-8")
        return 0
    if cmd == "start":
        d = _inst(args[1])
        st = json.loads((d / "state.json").read_text(encoding="utf-8"))
        st["running"] = True
        (d / "state.json").write_text(json.dumps(st), encoding="utf-8")
        return 0
    if cmd == "config" and args[1:3] == ["device", "add"]:
        ref, dev, kind = args[3], args[4], args[5]
        keys = dict(a.split("=", 1) for a in args[6:] if "=" in a)
        if kind not in ("proxy", "gpu"):
            print(f"Error: Haskap may not add a {kind} device", file=sys.stderr)
            return 1
        d = _inst(ref)
        st = json.loads((d / "state.json").read_text(encoding="utf-8"))
        if kind == "proxy":
            if keys.get("bind") != "instance":
                print("Error: a proxy device must listen inside the instance", file=sys.stderr)
                return 1
            listen = keys["listen"].removeprefix("unix:")
            connect = keys["connect"].removeprefix("unix:")
            p = subprocess.Popen([sys.executable, "-I", __file__, "--relay", listen, connect],
                                 start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(100):
                if os.path.exists(listen):
                    break
                import time
                time.sleep(0.02)
            keys["pid"] = p.pid
        st["devices"][dev] = {"type": kind, **keys}
        (d / "state.json").write_text(json.dumps(st), encoding="utf-8")
        return 0
    if cmd == "exec":
        d = _inst(args[1])
        env, cwd, i = {}, None, 2
        while i < len(args) and args[i] != "--":
            if args[i] == "--env":
                k, _, v = args[i + 1].partition("=")
                env[k] = v
                i += 2
            elif args[i] == "--cwd":
                cwd = args[i + 1]
                i += 2
            elif args[i] in ("--user", "--group"):
                i += 2
            else:
                i += 1
        inner = args[i + 1:]
        if d.name.startswith("hx-base-"):
            return 0          # the image's preparation: recorded, not run here
        if not cwd or not os.path.isdir(cwd):
            cwd = str(d / "home")
        if not os.path.isdir(env.get("HOME", "")):
            env["HOME"] = str(d / "home")
        return subprocess.call(inner, cwd=cwd, env=env)
    if cmd == "file" and args[1] == "pull":
        src = "/" + args[2].split(":", 1)[-1].split("/", 1)[1]
        shutil.copyfile(src, args[3])
        return 0
    if cmd == "snapshot":
        d = _inst(args[2])
        st = json.loads((d / "state.json").read_text(encoding="utf-8"))
        if args[1] == "create":
            st["snapshots"].append(args[3])
        (d / "state.json").write_text(json.dumps(st), encoding="utf-8")
        return 0
    if cmd == "delete":
        d = _inst(args[1])
        if (d / "state.json").exists():
            st = json.loads((d / "state.json").read_text(encoding="utf-8"))
            for dev in st["devices"].values():
                if dev.get("pid"):
                    try:
                        os.killpg(int(dev["pid"]), signal.SIGTERM)
                    except OSError:
                        pass
                    try:
                        os.unlink(dev["listen"].removeprefix("unix:"))
                    except OSError:
                        pass
        shutil.rmtree(d, ignore_errors=True)
        (STATE / "deleted").mkdir(parents=True, exist_ok=True)
        (STATE / "deleted" / d.name).write_text("", encoding="utf-8")
        return 0
    print(f"Error: the stand-in does not do {cmd!r}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
