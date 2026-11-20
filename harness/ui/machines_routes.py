# harness/ui/machines_routes.py
# Purpose: Settings, Machines: what GET /api/machines answers (this PC and each machine added,
#   with state, CPUs, memory and GPU; the machines still waiting to join; this PC's capabilities
#   for the agents' profiles) and the changes POST /api/machines/... makes: add an existing
#   machine (its SSH address; set up by Ansible), start a new one (its cloud-init snippet) and
#   finish adding it, check a machine now, remove it, cancel a join, and save this PC's per-run
#   limits for measurements. Every change is refused from a browser that is not on this PC,
#   connected directly (the server checks that before calling here).
# Used by: harness.ui.server.

from __future__ import annotations

from harness.machines.registry import MachineError


# Returns: The Machines page's data.
def answer(state, needs: list[str] = ()) -> dict:
    from harness import catalog as cat_mod
    from harness.compute import resources, settings
    from harness.machines import capabilities, join, registry

    here = join.this_pc()
    here.update(capabilities.here(list(needs)))
    here.update(_this_pc_more())
    machines = [resources.machine_resource(m, limits=settings.defaults())
                for m in registry.load()]
    uses: dict[str, list[str]] = {}
    try:
        for p in cat_mod.catalog().profiles.values():
            for need in sorted(p.exec.host_needs):
                uses.setdefault(need, []).append(p.name)
    except Exception:  # noqa: BLE001 - the page still lists the machines
        uses = {}
    joins = [{"id": j["id"], "kind": j["kind"], "label": j.get("label") or "",
              "expires": j.get("expires")} for j in registry.joins()]
    return {"machines": [here, *machines], "joins": joins, "needs": list(needs),
            "uses": uses}


# Returns: What the Machines page says of this PC besides its CPUs and memory: its architecture
#   (harness.machines.inventory's short name) and the disk free where Haskap keeps its data, in
#   MiB; each left out when it cannot be read.
def _this_pc_more() -> dict:
    import platform
    import shutil

    from harness import paths
    from harness.machines import inventory

    out: dict = {}
    arch = inventory.short_arch(platform.machine())
    if arch:
        out["arch"] = arch
    try:
        out["disk_free_mb"] = int(shutil.disk_usage(paths.data_dir()).free // (1024 * 1024))
    except (OSError, ValueError):
        pass
    return out


# Applies ``action`` with ``body`` to machine ``mid`` ("" for adding one).
# Returns: {"ok": True, ...} or {"ok": False, "error"} in plain words.
def action(state, mid: str, act: str, body: dict) -> dict:
    from harness.compute import settings
    from harness.machines import join, registry

    try:
        if act == "add-existing":
            m = join.add_existing(str(body.get("label") or ""), str(body.get("user") or ""),
                                  str(body.get("host") or ""), _port(body))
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
        if mid == registry.LOCAL_ID and act == "limits":
            settings.save_defaults(body)
            return {"ok": True}
        if act == "check":
            return {"ok": True, "machine": _public(join.check(mid))}
        if act == "remove":
            if mid == registry.LOCAL_ID:
                return {"ok": False, "error": "This PC is always here."}
            # The machine's removal and every write it makes are harness.machines.join's.
            from harness.machines.join import remove as remove_machine

            return {"ok": True, "said": remove_machine(mid)}
    except (MachineError, ValueError, TypeError, OSError) as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": False, "error": "Choose add, check or remove."}


def _port(body: dict) -> int:
    p = body.get("port", 22)
    return int(p) if str(p).isdigit() else -1


# Returns: A machine as the page shows it (no secret is ever in a record; this keeps the page to
#   what it draws).
def _public(m: dict) -> dict:
    from harness.compute import resources

    return resources.machine_resource(m)
