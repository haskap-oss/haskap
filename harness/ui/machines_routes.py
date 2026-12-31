# harness/ui/machines_routes.py
# Purpose: Settings, Machines: what GET /api/machines answers (this PC and each machine added,
#   with state, CPUs, memory and GPU; the machines still waiting to join; this PC's capabilities
#   for the agents' profiles) and the changes POST /api/machines/... makes: add an existing
#   machine (its SSH address; set up by Ansible), add one reached by SSH alone without Incus
#   (harness.machines.ssh_machine), start a new one (its cloud-init snippet) and
#   finish adding it, check a machine now, remove it and cancel a join; on a Mac also this Mac's Linux VM (harness.machines.local_vm:
#   its state, set it up after the person's yes, stop it, remove it, and its memory and CPU
#   cores, checked against the Mac's limits); on a Linux PC the same for this PC's Linux VM
#   (harness.machines.kvm_vm, under its own id; once set up it is also one of the machines,
#   checked and removed as they are); on Windows the same for this PC's Linux VM there
#   (harness.machines.windows_vm: WSL 2 or QEMU, its own id). Every change is refused from a
#   browser that is not on
#   this PC, connected directly (the server checks that before calling here).
# Used by: harness.ui.server.

from __future__ import annotations

import sys

from harness.machines.registry import MachineError
from harness.runtime import once

# The id of this Mac's Linux VM in /api/machines/<id>/<action> (harness.machines.local_vm.ID).
LINUX_VM = "mac-linux-vm"
# The id of this PC's Linux VM (harness.machines.kvm_vm.ID).
PC_VM = "pc-linux-vm"
# The id of this PC's Linux VM on Windows (harness.machines.windows_vm.ID).
WIN_VM = "win-linux-vm"


# Returns: The Machines page's data.
def answer(state, needs: list[str] = ()) -> dict:
    # (What this PC can do starts bubblewrap to see: once for the answer.)
    with once.answer():
        return _answer(needs)


def _answer(needs: list[str]) -> dict:
    from harness import catalog as cat_mod
    from harness.compute import resources
    from harness.machines import capabilities, join, registry
    from harness.runtime.language import shown
    from harness.ui.words import tr_known

    here = join.this_pc()
    here.update(capabilities.here(list(needs)))
    here.update(_this_pc_more())
    # (Its words in the person's language: each kept with its saying, harness.runtime.language.)
    here["detail"] = shown(here.get("detail"))
    here["setup"] = {k: shown(v) for k, v in (here.get("setup") or {}).items()}
    if here.get("label") == "This PC":
        here["label"] = tr_known("This PC")
    machines = [{**resources.machine_resource(m),
                 "detail": registry.detail_shown(m)} for m in registry.load()]
    uses: dict[str, list[str]] = {}
    try:
        for p in cat_mod.catalog().profiles.values():
            for need in sorted(p.exec.host_needs):
                uses.setdefault(need, []).append(p.name)
    except Exception:  # noqa: BLE001 - the page still lists the machines
        uses = {}
    joins = [{"id": j["id"], "kind": j["kind"], "label": j.get("label") or "",
              "expires": j.get("expires")} for j in registry.joins()]
    out = {"machines": [here, *machines], "joins": joins, "needs": list(needs),
           "uses": uses}
    if sys.platform == "darwin":
        # This Mac's Linux VM (harness.machines.local_vm): its state, settings and limits.
        from harness.machines import local_vm

        out["linux_vm"] = local_vm.status()
    elif sys.platform.startswith("linux"):
        # This PC's Linux VM (harness.machines.kvm_vm): the same card, its own id.
        from harness.machines import kvm_vm

        out["linux_vm"] = kvm_vm.status()
    elif sys.platform == "win32":
        # This PC's Linux VM on Windows (harness.machines.windows_vm): the same card, its own
        # id, its backend (WSL 2 or QEMU).
        from harness.machines import windows_vm

        out["linux_vm"] = windows_vm.status()
    return out


# Returns: What the Machines page says of this PC besides its CPUs and memory: its architecture
#   (harness.machines.inventory's short name), the disk free where Haskap keeps its data, in MiB,
#   each left out when it cannot be read, and its graphics by the name the map gives them, with
#   whether a step can use them here ("gpu_for_steps", left out where that is not looked at).
def _this_pc_more() -> dict:
    import platform
    import shutil

    from harness import paths
    from harness.local_llm import hardware
    from harness.machines import inventory
    from harness.runtime import gpu

    out: dict = {}
    arch = inventory.short_arch(platform.machine())
    if arch:
        out["arch"] = arch
    try:
        out["disk_free_mb"] = int(shutil.disk_usage(paths.data_dir()).free // (1024 * 1024))
    except (OSError, ValueError):
        pass
    name, memory = hardware.graphics()
    out.update(gpu=name or "unknown", gpu_present=True if name else None, gpu_memory_mb=memory or None)
    if sys.platform.startswith("linux"):
        out["gpu_for_steps"] = not gpu.problem()
        if not name:
            out["gpu_present"] = out["gpu_for_steps"]
    return out


# Applies ``action`` with ``body`` to machine ``mid`` ("" for adding one).
# Returns: {"ok": True, ...} or {"ok": False, "error"} in plain words, in the person's language
#   (a MachineError keeps its saying: said_error_text).
def action(state, mid: str, act: str, body: dict) -> dict:
    from harness.machines import join, registry
    from harness.runtime.language import shown
    from harness.ui.words import said_error_text, tr

    try:
        if mid == LINUX_VM:
            return _linux_vm(act, body)
        if mid == PC_VM and act in ("set-up", "settings", "stop", "remove"):
            return _pc_vm(act, body)
        if mid == WIN_VM:
            return _win_vm(act, body)
        if act == "add-existing":
            m = join.add_existing(str(body.get("label") or ""), str(body.get("user") or ""),
                                  str(body.get("host") or ""), _port(body))
            return {"ok": True, "machine": _public(m)}
        if act == "add-ssh":
            # Reached by SSH alone, without Incus (harness.machines.ssh_machine).
            from harness.machines import ssh_machine

            m = ssh_machine.add(str(body.get("label") or ""), str(body.get("user") or ""),
                                str(body.get("host") or ""), _port(body))
            return {"ok": True, "machine": _public(m)}
        if act == "new-ssh":
            # The snippet for a new machine reached by SSH alone (no join: it is added by its
            # address once it is up).
            from harness.machines import ssh_machine

            return {"ok": True, **ssh_machine.start_new(str(body.get("label") or ""))}
        if act == "add-prepared":
            from harness.machines import ssh_machine

            m = ssh_machine.add(str(body.get("label") or ""), "", str(body.get("host") or ""),
                                _port(body), prepared=True)
            return {"ok": True, "machine": _public(m)}
        if act == "new":
            started = join.start_new(str(body.get("label") or ""))
            return {"ok": True, **started}
        if act == "finish":
            m = join.finish(str(body.get("join") or ""), label=str(body.get("label") or ""),
                            user=str(body.get("user") or ""), host=str(body.get("host") or ""),
                            port=_port(body))
            return {"ok": True, "machine": _public(m)}
        if act == "cancel":
            registry.drop_join(str(body.get("join") or ""))
            return {"ok": True}
        if act == "check":
            return {"ok": True, "machine": _public(join.check(mid))}
        if act == "remove":
            if mid == registry.LOCAL_ID:
                return {"ok": False, "error": tr("This PC is always here.")}
            # The machine's removal and every write it makes are harness.machines.join's.
            from harness.machines.join import remove as remove_machine

            return {"ok": True, "said": shown(remove_machine(mid))}
    except (MachineError, ValueError, TypeError, OSError) as exc:
        return {"ok": False, "error": said_error_text(exc)}
    return {"ok": False, "error": tr("Choose add, check or remove.")}


# The Mac app's Linux VM: "set-up" (downloads and makes it, in the background, only with the
# person's "confirm": true), "settings" (its memory in MB and CPU cores, checked against this
# Mac's limits; applied the next time it starts), "stop" and "remove".
def _linux_vm(act: str, body: dict) -> dict:
    from harness.machines import local_vm
    from harness.runtime.language import shown
    from harness.ui.words import tr

    if sys.platform != "darwin":
        return {"ok": False, "error": tr("The Linux VM is for the Mac app.")}
    if act == "set-up":
        why = local_vm.unavailable()
        if why:
            return {"ok": False, "error": tr("The Linux VM cannot be set up: {why}.",
                                             why=shown(why))}
        if body.get("confirm") is not True:
            return {"ok": False, "error": tr("Setting up the Linux VM downloads Debian and "
                                             "Haskap's Linux tools; confirm it first.")}
        local_vm.set_up_in_background()
    elif act == "settings":
        local_vm.save_settings({k: body[k] for k in ("memory_mb", "cpus") if k in body})
    elif act == "stop":
        local_vm.stop()
    elif act == "remove":
        # The VM's removal and every write it makes are harness.machines.local_vm's.
        from harness.machines.local_vm import remove as remove_vm

        remove_vm()
    else:
        return {"ok": False, "error": tr("Choose set-up, settings, stop or remove.")}
    return {"ok": True, "linux_vm": local_vm.status()}


# This PC's Linux VM (Linux with KVM): the same actions as the Mac's, by
# harness.machines.kvm_vm.
def _pc_vm(act: str, body: dict) -> dict:
    from harness.machines import kvm_vm
    from harness.runtime.language import shown
    from harness.ui.words import tr

    if not sys.platform.startswith("linux"):
        return {"ok": False, "error": tr("This PC's Linux VM is for a Linux PC.")}
    if act == "set-up":
        why = kvm_vm.unavailable()
        if why:
            return {"ok": False,
                    "error": tr("This PC's Linux VM cannot be set up: {why}.", why=shown(why))}
        if body.get("confirm") is not True:
            return {"ok": False, "error": tr("Setting up this PC's Linux VM downloads Debian; "
                                             "confirm it first.")}
        kvm_vm.set_up_in_background()
    elif act == "settings":
        kvm_vm.save_settings({k: body[k] for k in ("memory_mb", "cpus") if k in body})
    elif act == "stop":
        kvm_vm.stop()
    elif act == "remove":
        # The VM's removal and every write it makes are harness.machines.kvm_vm's.
        from harness.machines.kvm_vm import remove as remove_vm

        remove_vm()
    return {"ok": True, "linux_vm": kvm_vm.status()}


# This PC's Linux VM on Windows: the Mac's actions, by harness.machines.windows_vm, its settings
# also its backend ("auto", "wsl", "qemu"; applied when it is next made).
def _win_vm(act: str, body: dict) -> dict:
    from harness.machines import windows_vm
    from harness.runtime.language import shown
    from harness.ui.words import tr

    if sys.platform != "win32":
        return {"ok": False, "error": tr("This PC's Linux VM on Windows is for a Windows PC.")}
    if act == "set-up":
        why = windows_vm.unavailable()
        if why:
            return {"ok": False,
                    "error": tr("This PC's Linux VM cannot be set up: {why}.", why=shown(why))}
        if body.get("confirm") is not True:
            return {"ok": False, "error": tr("Setting up this PC's Linux VM downloads Debian; "
                                             "confirm it first.")}
        windows_vm.set_up_in_background()
    elif act == "settings":
        windows_vm.save_settings({k: body[k] for k in ("memory_mb", "cpus", "backend")
                                  if k in body})
    elif act == "stop":
        windows_vm.stop()
    elif act == "remove":
        # The VM's removal and every write it makes are harness.machines.windows_vm's.
        from harness.machines.windows_vm import remove as remove_vm

        remove_vm()
    else:
        return {"ok": False, "error": tr("Choose set-up, settings, stop or remove.")}
    return {"ok": True, "linux_vm": windows_vm.status()}


def _port(body: dict) -> int:
    p = body.get("port", 22)
    return int(p) if str(p).isdigit() else -1


# Returns: A machine as the page shows it (no secret is ever in a record; this keeps the page to
#   what it draws), its line in the person's language (registry.detail_shown).
def _public(m: dict) -> dict:
    from harness.compute import resources
    from harness.machines import registry

    return {**resources.machine_resource(m), "detail": registry.detail_shown(m)}
