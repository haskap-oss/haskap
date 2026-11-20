# harness/haskap_agents/machines_view.py
# Purpose: The machines as Haskap's planner reads them (its list_machines and check_fit tools):
#   this PC and each machine added (harness.machines), with what each has (CPUs, memory, GPU and
#   its memory, disk, architecture), Haskap's share of it (its Incus project's limits) and what
#   is free of that now, as last read; and whether a plan step fits on one, with each reason it
#   does not and what would work instead (harness.machines.fit). Nothing here places a step:
#   a step runs on a machine only when the plan the person approves says so.
# Used by: harness.haskap_agents.tools, harness.haskap_agents.planner, tests/haskap_agents.

from __future__ import annotations

import json


def _gb(mb) -> float | None:
    return None if mb in (None, "") else round(float(mb) / 1024, 1)


# Returns: Machine record ``m`` (or this PC's, from fit.this_pc) as the planner is told it.
def machine_row(m: dict) -> dict:
    from harness.compute import resources
    from harness.machines import placement, registry

    local = m.get("kind") == "local"
    facts = m.get("facts") if isinstance(m.get("facts"), dict) else {}
    extra = resources.share_of(facts)
    g = facts.get("gpu") if isinstance(facts.get("gpu"), dict) else {}
    why = "" if local else placement.problem(str(m.get("id") or ""))
    row = {"id": registry.LOCAL_ID if local else str(m.get("id") or ""),
           "label": str(m.get("label") or m.get("id") or ""),
           "kind": "this PC" if local else "machine", "ready": not why,
           **({"why_not_ready": why} if why else {}),
           "cpus": facts.get("cpus"), "memory_gb": _gb(facts.get("memory_mb")),
           "gpu": ({"name": g.get("name") or "GPU", "memory_gb": _gb(g.get("memory_mb")),
                    "count": g.get("count") or 1} if g.get("present") else
                   None if g else "not known"),
           "platform": extra["platform"] or None,
           "disk_free_gb": _gb(extra["disk_free_mb"])}
    if not local:
        share, free = extra["share"], extra["free"]
        row["haskaps_share"] = ({"memory_gb": _gb(share.get("memory_mb")),
                                 "cpus": share.get("cpus"),
                                 "disk_gb": _gb(share.get("disk_mb")),
                                 "steps_at_once": share.get("instances")}
                                if share else "not read yet")
        if free:
            row["free_now"] = {"memory_gb": _gb(free.get("memory_mb")),
                               "disk_gb": _gb(free.get("disk_mb"))}
        row["checked"] = m.get("checked")
    return row


# Returns: Every machine (this PC first) as the planner is told it.
def machines() -> list[dict]:
    from harness.machines import fit, registry

    try:
        added = registry.load()
    except Exception:  # noqa: BLE001 - unreadable settings: only this PC
        added = []
    return [machine_row(fit.this_pc()), *(machine_row(m) for m in added)]


# list_machines: the machines with their resources and Haskap's free share of each.
# Returns: (the text the agent is told, is_error).
def list_machines(_a: dict) -> tuple[str, bool]:
    rows = machines()
    note = ("Resources are as last read (Settings, Machines: Check now reads them again). A "
            "machine's haskaps_share is what its Incus project lets Haskap use; a step's "
            "instance must fit in it.")
    if len(rows) == 1:
        note += " The person has added no machine: every step runs on this PC."
    return json.dumps({"machines": rows, "note": note}, indent=1), False


# Returns: (the needs of a step of ``entry`` on ``connection`` with the plan's inferred needs
#   ``raw``, the problems found).
def needs_of(entry: str, raw, connection: str = "") -> tuple[dict | None, list[str]]:
    from harness.entries import registry
    from harness.machines import fit

    try:
        e = registry.get(str(entry or ""))
    except ValueError as exc:
        return None, [f"the catalog cannot be read: {exc}"]
    if e is None:
        return None, [f"there is no catalog entry {entry!r}"]
    inf, problems = fit.inferred(raw)
    why = fit.inferred_problem(e.manifest, inf)
    if why:
        problems.append(why)
    if problems:
        return None, problems
    return fit.step_needs(e.manifest, inf, connection), []


# Returns: Whether a step of ``entry`` (with inferred needs ``raw``) fits on machine ``key``:
#   {"fits", "reasons", "not_known", "machine", "label", "offer" (what would work instead, when
#   it does not fit), "needs" (in words)}, or the problems with what was asked.
def check(entry: str, key: str, raw=None, connection: str = "") -> tuple[dict | None, list[str]]:
    from harness.machines import fit, registry

    needs, problems = needs_of(entry, raw, connection)
    if needs is None:
        return None, problems
    try:
        machine = fit.machine_of(str(key or ""))
    except registry.MachineError:
        names = ", ".join(f"{r['id']} ({r['label']})" for r in machines())
        return None, [f"there is no machine {key!r}; the machines are: {names}"]
    got = fit.fit(needs, machine)
    out = {**got.as_dict(), "needs": words(needs)}
    if not got.ok:
        out["offer"] = fit.offer(needs, got.machine, got)
    return out, []


# Returns: Step needs ``needs`` (fit.step_needs) in words.
def words(needs: dict) -> str:
    from harness.machines import fit

    parts = [f"{fit.gb(needs['memory_mb'])} of memory"]
    if needs.get("gpu") == "required":
        parts.append("a GPU" + (f" with at least {fit.gb(needs['gpu_memory_mb'])} of memory"
                                if needs.get("gpu_memory_mb") else ""))
    elif needs.get("gpu") == "optional":
        parts.append("a GPU when there is one")
    if needs.get("disk_mb"):
        parts.append(f"{fit.gb(needs['disk_mb'])} of disk")
    if needs.get("platforms"):
        parts.append(" or ".join(needs["platforms"]))
    return ", ".join(parts)


# check_fit: whether a step fits on a machine, with each reason it does not.
# Returns: (the text the agent is told, is_error).
def check_fit(a: dict, connection: str = "") -> tuple[str, bool]:
    got, problems = check(str(a.get("entry") or ""), str(a.get("machine") or ""),
                          a.get("needs"), connection)
    if got is None:
        return "Not checked: " + "; ".join(problems) + ".", True
    return json.dumps(got, indent=1), False
