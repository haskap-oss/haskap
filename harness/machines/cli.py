# harness/machines/cli.py
# Purpose: `harness machines`: the Machines page in a terminal: list this PC and the machines
#   added, add an existing machine (set up by Ansible; --ask-sudo-password when its sudo wants
#   one, asked by Ansible in this terminal and never kept), make a new machine's cloud-init
#   snippet and finish adding it, check one now, remove one.
# Used by: harness.cli (add_parser), tests/machines.

from __future__ import annotations

import argparse
import sys


def add_parser(sub) -> None:
    p = sub.add_parser("machines", help="this PC and the other computers steps can run on, "
                                        "each step in an Incus instance there")
    a = p.add_subparsers(dest="machines_action", required=True)
    a.add_parser("list", help="this PC and each machine added, with its state")
    add = a.add_parser("add", help="add an existing machine you can log in to with ssh")
    add.add_argument("address", help="user@host")
    add.add_argument("--port", type=int, default=22)
    add.add_argument("--name", default="", help="the name shown for it")
    add.add_argument("--ask-sudo-password", action="store_true",
                     help="its sudo asks for a password: Ansible asks you for it here")
    new = a.add_parser("new", help="print the cloud-init snippet for a machine you are about to "
                                   "create")
    new.add_argument("--name", default="")
    fin = a.add_parser("finish", help="finish adding a new machine once it is up")
    fin.add_argument("join", help="the join id `new` printed")
    fin.add_argument("address", help="user@host (the user is haskap)")
    fin.add_argument("--port", type=int, default=22)
    fin.add_argument("--name", default="")
    for name in ("check", "remove"):
        x = a.add_parser(name, help=f"{name} a machine")
        x.add_argument("machine", help="its id or name")
    p.set_defaults(func=run)


def _split(address: str) -> tuple[str, str]:
    user, sep, host = address.partition("@")
    if not sep:
        raise SystemExit("give the address as user@host")
    return user, host


# Returns: The exit code (0, or 1 with the reason on standard error).
def run(args: argparse.Namespace) -> int:
    from harness.machines import join, registry

    act = args.machines_action
    try:
        if act == "list":
            here = join.this_pc()
            print(f"{registry.LOCAL_ID}: This PC -- {here.get('detail')}")
            for m in registry.load():
                f = m.get("facts") or {}
                gpu = (f.get("gpu") or {}).get("name") or "none"
                print(f"{m['id']}: {m.get('label')} ({m['ssh']['user']}@{m['ssh']['host']}) -- "
                      f"{m.get('state')}; {f.get('cpus')} CPUs, {f.get('memory_mb')} MB, "
                      f"GPU {gpu}")
            for j in registry.joins():
                print(f"{j['id']}: {j.get('label') or 'a new machine'} -- waiting to join")
            return 0
        if act == "add":
            user, host = _split(args.address)
            m = join.add_existing(args.name, user, host, args.port,
                                  ask_sudo=args.ask_sudo_password)
            print(f"{m['id']}: {m['label']} added")
            return 0
        if act == "new":
            started = join.start_new(args.name)
            print(started["user-data"])
            print(f"# Join id: {started['join']} (then: harness machines finish "
                  f"{started['join']} {started['user']}@ADDRESS)", file=sys.stderr)
            return 0
        if act == "finish":
            user, host = _split(args.address)
            m = join.finish(args.join, label=args.name, user=user, host=host, port=args.port)
            print(f"{m['id']}: {m['label']} added")
            return 0
        if act == "check":
            m = join.check(registry.get(args.machine)["id"])
            print(f"{m['id']}: {m.get('state')} -- {m.get('detail')}")
            return 0 if m.get("state") == "ready" else 1
        if act == "remove":
            print(join.remove(registry.get(args.machine)["id"]))
            return 0
    except registry.MachineError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 2
