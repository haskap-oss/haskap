# harness/machines/fresh.py
# Purpose: What the machines added to Haskap have (CPUs, memory, GPU, free disk, system), read again by
#   itself when the map of them opens: what "Check now" reads (harness.machines.join, .ssh_machine), in the
#   background, one thread a machine. A machine is passed over when it was checked or tried in the last
#   AGAIN_SECONDS, when a step is at work there and when it does not answer; this PC's Linux VM always is,
#   since a check would start it. The logins are those of every connection to a machine
#   (harness.machines.tunnel: never a password, never a question about a key).
#   Nothing the person does is undone: what was read is saved only while the record is still there and is
#   the one it was read for (no Check now since, not removed, not added again), and a read that fails saves
#   nothing, so a machine that is off keeps its last facts and how it stood.
#   Of a machine with Incus only what SSH tells is read: asking its Incus takes the tunnel on the port its
#   steps use too, which a step starting at that moment would find taken. Its state, and what Haskap may use
#   there, stay as the last Check now found them.
# Used by: harness.ui.machine_map (fresh), tests/machines/test_fresh.py.

from __future__ import annotations

import json
import threading
import time

from harness.machines import inventory, join, registry, ssh_machine, tunnel

# How long what a check found is new enough, and a machine that was tried is left alone.
AGAIN_SECONDS = 300.0

_LOCK = threading.Lock()
_TRIED: dict[str, float] = {}


# Returns: Whether machine record ``m`` is due to be read again now; it then counts as tried.
def _due(m: dict) -> bool:
    try:
        checked = float(m.get("checked") or 0)
    except (TypeError, ValueError):
        checked = 0.0
    if m.get("vm") or abs(time.time() - checked) < AGAIN_SECONDS or not (registry.address_of(m) or ("",))[0]:
        return False
    with _LOCK:
        tried = _TRIED.get(str(m["id"]))
        if tried is not None and time.monotonic() - tried < AGAIN_SECONDS:
            return False
        _TRIED[str(m["id"])] = time.monotonic()
    return True


# Returns: ``facts`` of a machine with Incus with ``told`` (what it said over SSH) in them. Its GPUs stay as
#   its Incus named them, each of them, unless SSH tells of others: there are none now, there are some now,
#   or the first has another memory.
def _with(facts: dict, told: dict) -> dict:
    was, now = facts.get("gpu") or {}, told.get("gpu") or {}
    sizes = [g.get("memory_mb") for g in facts.get("gpus") or [was]]
    if bool(was.get("present")) == bool(now.get("present")) and now.get("memory_mb") in (None, *sizes):
        told = {k: v for k, v in told.items() if k != "gpu"}
    return inventory.merge(facts, None, told)


# Reads machine record ``m`` and saves what it has now.
def _read(m: dict, ssh_run, prober) -> None:
    try:
        if m.get("kind") == "ssh":
            state, detail, facts = ssh_machine.read(m, ssh_run=ssh_run, prober=prober)
            if state != "ready":
                return
            found = {"state": state, **registry.detail(detail), "facts": facts, "checked": time.time()}
        else:
            p = ssh_run(m, join.FACTS)
            if p.returncode != 0:
                return
            found = {"facts": _with(m.get("facts") or {}, join._facts(json.loads(p.stdout.strip().splitlines()[-1])))}

        # Saves it in the record as it is now, when that is still the one it was read for.
        def change(r: dict) -> None:
            if all(r.get(k) == m.get(k) for k in ("checked", "ssh", "kind")):
                r.update(found)

        registry.update(m["id"], change)
    except Exception:  # noqa: BLE001 - it could not be read, said nonsense or was removed: its record stays
        return


# Starts reading again each machine that is due, does not have its id in ``busy`` (a step is at work there)
# and answers (``answers(host, port)``).
# Returns: The threads that ask and read, one a machine.
def start(busy, answers, *, ssh_run=tunnel.run, prober=None) -> list[threading.Thread]:
    # Asks machine ``m`` whether it is there, then reads it.
    def look(m: dict) -> None:
        if answers(m["ssh"]["host"], int(m["ssh"]["port"])):
            _read(m, ssh_run, prober)

    out = []
    for m in registry.load():
        if m.get("id") and m["id"] not in busy and _due(m):
            out.append(threading.Thread(target=look, args=(m,), name="machine-fresh", daemon=True))
            out[-1].start()
    return out


__all__ = ("AGAIN_SECONDS", "start")
