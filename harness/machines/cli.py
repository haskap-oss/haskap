# harness/machines/cli.py
# Purpose: `harness machines`: the Machines page in a terminal: list this PC and the machines
#   added, add an existing machine (set up by Ansible; --ask-sudo-password when its sudo wants
#   one, asked by Ansible in this terminal and never kept; --without-incus for one reached by
#   SSH alone, harness.machines.ssh_machine), make a new machine's cloud-init
#   snippet and finish adding it, check one now, remove one; and the Linux VM on this computer
#   (`vm`): this Mac's (harness.machines.local_vm), or on a Linux PC with KVM this PC's
#   (harness.machines.kvm_vm, a machine steps can be placed on).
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
    add.add_argument("--prepared", action="store_true",
                     help="with --without-incus: the machine was made from the snippet `new "
                          "--without-incus` printed, so nothing is installed from here (give "
                          "haskap-steps@ADDRESS)")
    add.add_argument("--without-incus", action="store_true",
                     help="no Incus there: each step runs in its bubblewrap sandbox as a user of "
                          "its own (it needs systemd; containers such as RunPod pods, Vast.ai "
                          "and Modal are not supported)")
    add.add_argument("--appliances", action="store_true",
                     help="with --without-incus: let Haskap's user there reach the machine's own "
                          "Docker, for an entry whose appliance runs on it (such as ARTEX). This "
                          "is root-equivalent on that machine, so use it only on a disposable "
                          "machine you keep for appliances")
    new = a.add_parser("new", help="print the cloud-init snippet for a machine you are about to "
                                   "create")
    new.add_argument("--name", default="")
    new.add_argument("--without-incus", action="store_true",
                     help="the snippet sets the machine up for bubblewrap steps (no Incus); "
                          "then: harness machines add haskap-steps@ADDRESS --without-incus "
                          "--prepared")
    new.add_argument("--appliances", action="store_true",
                     help="the snippet also lets Haskap's user there reach the machine's own "
                          "Docker, for an entry whose appliance runs on it (root-equivalent "
                          "there; use a disposable machine you keep for appliances)")
    fin = a.add_parser("finish", help="finish adding a new machine once it is up")
    fin.add_argument("join", help="the join id `new` printed")
    fin.add_argument("address", help="user@host (the user is haskap)")
    fin.add_argument("--port", type=int, default=22)
    fin.add_argument("--name", default="")
    for name in ("check", "remove"):
        x = a.add_parser(name, help=f"{name} a machine")
        x.add_argument("machine", help="its id or name")
    vm = a.add_parser("vm", help="the Linux VM on this computer (a Mac's, or a Linux PC's with "
                                 "KVM): status, set-up, start, stop, remove, settings")
    vm.add_argument("vm_action", choices=("status", "set-up", "start", "stop", "remove",
                                          "settings"))
    vm.add_argument("--memory-mb", type=int, help="with settings: its memory in MB")
    vm.add_argument("--cpus", type=int, help="with settings: its CPU cores")
    vm.add_argument("--backend", choices=("auto", "wsl", "qemu"),
                    help="with settings, on Windows: WSL 2, QEMU, or WSL 2 where it works")
    vm.add_argument("--yes", action="store_true",
                    help="with set-up: download Debian (and on a Mac Haskap's Linux tools) "
                         "without asking")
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
        if act == "vm":
            return _vm(args)
        if act == "list":
            here = join.this_pc()
            print(f"{registry.LOCAL_ID}: This PC -- {here.get('detail')}")
            for m in registry.load():
                f = m.get("facts") or {}
                gpu = (f.get("gpu") or {}).get("name") or "none"
                how = ", without Incus" if m.get("kind") == "ssh" else ""
                if m.get("vm") == "kvm":
                    how = ", a VM on this PC, without Incus"
                print(f"{m['id']}: {m.get('label')} ({m['ssh']['user']}@{m['ssh']['host']}{how}) -- "
                      f"{m.get('state')}; {f.get('cpus')} CPUs, {f.get('memory_mb')} MB, "
                      f"GPU {gpu}")
            for j in registry.joins():
                print(f"{j['id']}: {j.get('label') or 'a new machine'} -- waiting to join")
            return 0
        if act == "add":
            user, host = _split(args.address)
            if args.without_incus:
                from harness.machines import ssh_machine

                m = ssh_machine.add(args.name, user, host, args.port,
                                    ask_sudo=args.ask_sudo_password, prepared=args.prepared,
                                    appliances=args.appliances)
            else:
                if args.appliances:
                    raise SystemExit("--appliances needs --without-incus (an appliance runs on "
                                     "the machine's own Docker, not in an Incus instance)")
                m = join.add_existing(args.name, user, host, args.port,
                                      ask_sudo=args.ask_sudo_password)
            print(f"{m['id']}: {m['label']} added")
            return 0
        if act == "new":
            if args.without_incus:
                from harness.machines import ssh_machine

                started = ssh_machine.start_new(args.name, appliances=args.appliances)
                print(started["user-data"])
                print(f"# Once it is up: harness machines add {started['user']}@ADDRESS "
                      "--without-incus --prepared"
                      + (" --appliances" if args.appliances else ""), file=sys.stderr)
                return 0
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


# `harness machines vm ...`: this Mac's Linux VM (harness.machines.local_vm), on Windows this
# PC's (harness.machines.windows_vm: WSL 2 or QEMU; --backend chooses), or on Linux this PC's
# (harness.machines.kvm_vm: the same actions; it is set up as a machine of its own).
def _vm(args: argparse.Namespace) -> int:
    if sys.platform == "darwin":
        from harness.machines import local_vm
    elif sys.platform == "win32":
        from harness.machines import windows_vm as local_vm
    else:
        from harness.machines import kvm_vm as local_vm

    act = args.vm_action
    if act == "set-up":
        why = local_vm.unavailable()
        if why:
            print(f"The Linux VM cannot be set up: {why}.", file=sys.stderr)
            return 1
        if not args.yes:
            mb = local_vm.download_bytes() // (1024 * 1024)
            what = {"darwin": "Debian 13 and the VM's runner",
                    "win32": "Debian 13 (and QEMU, where WSL 2 is not there)"}.get(
                        sys.platform, "Debian 13")
            if input(f"Download {what} (about {mb} MB) and set the "
                     "Linux VM up? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        local_vm.set_up(lambda phase, done=0, total=0: print(
            local_vm.PHASES.get(phase, phase)) if not done else None)
    elif act == "start":
        with local_vm.use():
            pass
    elif act == "stop":
        local_vm.stop()
    elif act == "remove":
        print(local_vm.remove())
        return 0
    elif act == "settings":
        local_vm.save_settings({k: v for k, v in (("memory_mb", args.memory_mb),
                                                   ("cpus", args.cpus),
                                                   ("backend", getattr(args, "backend", None)))
                                if v is not None})
    st = local_vm.status()
    print(f"{st['label']}: {st['state']} -- {st['detail']} "
          f"({st['settings']['memory_mb']} MB, {st['settings']['cpus']} cores)")
    return 0
