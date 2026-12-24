# harness/machines/beside.py
# Purpose: Which machine each route of a plan runs on, when several run at the same time. fit.py says
#   whether one step fits on one machine; here is what they need together: assign() gives routes that
#   this PC has no memory for beside the others a machine the person added, choices() is what the
#   plan card offers for one route or step, and turn() has a step on a machine wait, within one
#   Haskap process, until the steps already there leave it the room it needs.
# Used by: harness.haskap_agents.planner (a plan's steps as they are proposed, and as the person
#   moves them), harness.ui.plan_runs (the card's choices), harness.host.graph (a step's turn),
#   tests/machines/test_beside.py.
#
# A step's memory is its entry's limit (compute.memory_mb), so what routes need together is the most
# they may use, not what they will: this PC, which holds no step to a share, is only ever left for
# a machine that has the room, and nothing is refused for it.

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator

from harness.machines import fit, registry

# How much of this PC's memory routes that run at the same time are given before the next one goes to
# another machine: the rest is the person's.
OWN_PART = 0.75

# The steps running on each machine now: {machine id: [MiB of each]}.
_HELD: dict[str, list[int]] = {}
_ROOM = threading.Condition()


# Returns: The needs (fit.step_needs) of plan step ``s`` on connection kind ``connection``; None when
#   its entry is not in the catalog.
def _needs(s: dict, connection: str) -> dict | None:
    from harness.entries import registry as entries

    try:
        e = entries.get(str(s.get("entry") or ""))
    except ValueError:
        return None
    return fit.step_needs(e.manifest, s.get("needs") or {}, connection) if e is not None else None


# Returns: What ``needs`` take on ``machine`` in MiB (with its instance, where a step gets one).
def _size(needs: dict, machine: dict) -> int:
    from harness.machines import placement

    own = int(needs.get("memory_mb") or placement.DEFAULT_MEMORY_MB)
    return own + (0 if machine.get("kind") in ("local", "ssh") else placement.OVERHEAD_MB)


# Returns: The memory ``machine`` has for Haskap's steps now, in MiB, as last read, and how many more
#   steps it takes at once (each None when nobody knows, or there is no limit).
def room_of(machine: dict) -> tuple[int | None, int | None]:
    facts = machine.get("facts") if isinstance(machine.get("facts"), dict) else {}
    if machine.get("kind") == "local":
        total = facts.get("memory_mb")
        return (int(total * OWN_PART) if total else None), None
    share = facts.get("share") if isinstance(facts.get("share"), dict) else {}
    used = facts.get("used") if isinstance(facts.get("used"), dict) else {}
    limit = share.get("memory_mb") or facts.get("memory_mb")
    most = share.get("instances")
    return (max(int(limit) - int(used.get("memory_mb") or 0), 0) if limit else None,
            max(int(most) - int(used.get("instances") or 0), 0) if most else None)


# Takes the room route ``steps`` needs on machine ``m`` off what is ``left`` there ({machine id: [MiB,
#   more steps]}, each None for no limit).
def _take(left: dict[str, list], m: dict, steps: list[dict], connection: str) -> None:
    size = max((_size(n, m) for s in steps if (n := _needs(s, connection))), default=0)
    mb, more = left[str(m["id"])]
    left[str(m["id"])] = [None if mb is None else mb - size, None if more is None else more - 1]


# Gives each route in ``parts`` (planner._side_by_side: lists of plan steps, a list of routes where
#   some run at the same time) that names no machine one to run on, when this PC has no memory for
#   all of a group at once: the first of them stay here, the next goes to the machine the person
#   added that fits every step of it and has the most room left. One that fits nowhere else stays
#   here. ``connection``: the kind of connection the steps run on.
# Returns: The routes it placed ([{"route", "machine", "label"}]); their steps carry "machine",
#   "machine_label" and "placed_by": "haskap".
def assign(parts: list, connection: str = "") -> list[dict]:
    machines = [m for m in registry.load() if m.get("state") == "ready"]
    placed: list[dict] = []
    if not machines:
        return placed
    here = fit.this_pc()
    for part in parts:
        if not isinstance(part[0], list):
            continue
        left: dict[str, list] = {str(m["id"]): list(room_of(m)) for m in (here, *machines)}

        by_id = {str(m["id"]): m for m in machines}
        free = []
        for steps in part:
            named = {str(s.get("machine") or "") for s in steps} - {""}
            if not named and not any(s.get("owner") for s in steps):
                free.append(steps)
            for key in named:
                _take(left, by_id.get(key, here), steps, connection)
        for steps in free:
            needs = [n for s in steps if (n := _needs(s, connection))]
            size = max((_size(n, here) for n in needs), default=0)
            room = left[registry.LOCAL_ID][0]
            if len(needs) < len(steps) or room is None or size <= room:
                _take(left, here, steps, connection)
                continue
            good = [m for m in machines if all(fit.fit(n, m).ok for n in needs)
                    and (left[str(m["id"])][1] is None or left[str(m["id"])][1] > 0)
                    and (left[str(m["id"])][0] or 0) >= max(_size(n, m) for n in needs)]
            if not good:
                _take(left, here, steps, connection)
                continue
            m = max(good, key=lambda m: left[str(m["id"])][0])
            _take(left, m, steps, connection)
            label = str(m.get("label") or m["id"])
            for s in steps:
                s.update(machine=str(m["id"]), machine_label=label, placed_by="haskap")
            placed.append({"route": str(steps[0].get("route") or ""), "machine": str(m["id"]), "label": label})
    return placed


# Returns: Where plan steps ``steps`` (one route's, or one step) can run, this PC first: [{"id"
#   ("local" for this PC), "name", "fits", "why" (why not, in plain words), "lacks" (what each reason
#   is about: fit.Fit.lacks)}]; [] when the person added no machine.
def choices(steps: list[dict], connection: str = "") -> list[dict]:
    machines = registry.load()
    if not machines:
        return []
    needs = [_needs(s, connection) for s in steps]
    out = []
    for m in (fit.this_pc(), *machines):
        got = [fit.fit(n, m) for n in needs if n is not None]
        why = [w for f in got for w in f.reasons]
        out.append({"id": "local" if m.get("kind") == "local" else str(m["id"]),
                    "name": str(m.get("label") or m["id"]), "fits": not why,
                    "why": "; ".join(dict.fromkeys(why)),
                    "lacks": list(dict.fromkeys(k for f in got for k in f.lacks))})
    return out


# Holds room for one step of manifest ``m`` on machine ``key`` while it runs, waiting first, for as
#   long as other steps of this process run there, until there is enough. ``waits`` is called once
#   when it has to wait. A step alone there never waits: whether it fits is fit.at_start's to say.
@contextlib.contextmanager
def turn(key: str, m, waits: Callable[[], None] = lambda: None) -> Iterator[None]:
    try:
        machine = fit.machine_of(key)
    except registry.MachineError:
        yield
        return
    key = str(machine.get("id") or key)
    # (This PC's own Incus gives each step an instance too, but holds them to no share.)
    limit, most = (None, None) if machine.get("kind") == "local" else room_of(machine)
    size = _size({"memory_mb": m.compute.memory_mb}, machine)
    with _ROOM:
        told = False
        while (now := _HELD.get(key)) and (limit is not None and sum(now) + size > limit
                                           or most is not None and len(now) >= most):
            if not told:
                told = True
                waits()
            _ROOM.wait(1.0)
        _HELD.setdefault(key, []).append(size)
    try:
        yield
    finally:
        with _ROOM:
            _HELD[key].remove(size)
            if not _HELD[key]:
                del _HELD[key]
            _ROOM.notify_all()


__all__ = ("assign", "choices", "room_of", "turn")
