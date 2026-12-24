# harness/ui/machine_map.py
# Purpose: The map on Settings, Machines: this PC, each machine added to it, whether each answers now,
#   and every step of a run at work on each at this moment, with the room Haskap has there and how much
#   of it those steps may take. A machine answers when its SSH port takes a connection: nothing is sent
#   and nobody logs in, so it can be asked often. This PC's Linux VM is off until a step needs it, which
#   is said, not taken for a fault.
# Used by: harness.ui.server (GET /api/machines/map), harness/ui/page/machine_map.js,
#   tests/ui/test_machine_map.py.

from __future__ import annotations

import contextlib
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# How long to wait for a machine to take a connection, and how long an answer is kept.
ANSWER_SECONDS = 1.5
KEEP_SECONDS = 10.0

_LOCK = threading.Lock()
_SEEN: dict[tuple[str, int], tuple[float, bool]] = {}


# Returns: Whether something takes connections on ``host``:``port`` now (as found in the last
#   KEEP_SECONDS).
def answers(host: str, port: int) -> bool:
    key = (host, port)
    with _LOCK:
        hit = _SEEN.get(key)
    if hit is not None and time.monotonic() - hit[0] < KEEP_SECONDS:
        return hit[1]
    try:
        with socket.create_connection(key, timeout=ANSWER_SECONDS):
            ok = True
    except (OSError, UnicodeError):
        ok = False
    with _LOCK:
        _SEEN[key] = (time.monotonic(), ok)
    return ok


# Returns: How machine record ``m`` stands now: "on", "off" (it does not answer), "asleep" (this PC's
#   Linux VM, which starts when a step needs it) or "unchecked" (its address is not known).
def standing(m: dict) -> str:
    ssh = m.get("ssh") if isinstance(m.get("ssh"), dict) else {}
    try:
        host, port = str(ssh.get("host") or ""), int(ssh.get("port") or 22)
    except (TypeError, ValueError):
        return "unchecked"
    if m.get("vm"):
        from harness.machines import kvm_vm

        with contextlib.suppress(Exception):
            return "on" if kvm_vm.status().get("running") else "asleep"
    if not host:
        return "unchecked"
    return "on" if answers(host, port) else "off"


# Returns: The steps at work now, by the id of the machine each runs on ("local" for this PC):
#   {machine: [{"run_id", "goal", "conversation" (whose plan it is, "" for none), "step", "label",
#   "entry", "route", "lead" (host_runs.flow_of's), "began", "memory_mb" (the most it may use)}]}.
def at_work(state) -> dict[str, list[dict]]:
    from harness.entries import registry as entries
    from harness.host import runs as host_runs_list
    from harness.host import step_time
    from harness.machines import registry
    from harness.ui import host_runs

    out: dict[str, list[dict]] = {}
    root = host_runs.root_of(state)
    for r in host_runs_list.list_runs(root)[:50]:
        if r.get("state") != "running":
            continue
        folder = Path(r["folder"])
        wf = host_runs._read(folder / "host" / "workflow.json") or {}
        plan = host_runs.plan_of(state, r["run_id"]) or {}
        steps = {s["id"]: s for s in host_runs.flow_of(wf)}
        nodes = {str(n.get("id")): n for n in wf.get("nodes") or [] if isinstance(n, dict)}
        for nid, times in step_time.runs_by_node(step_time.estimate._jsonl(folder / "audit.jsonl")).items():
            last = times[-1] if times else {}
            if not last.get("start") or last.get("end"):
                continue
            entry = str(last.get("entry") or "")
            found = None
            with contextlib.suppress(ValueError):
                found = entries.get(entry)
            s, n = steps.get(nid) or {}, nodes.get(nid) or {}
            key = str(last.get("machine") or "") or "local"
            out.setdefault("local" if key == registry.LOCAL_ID else key, []).append({
                "run_id": r["run_id"], "goal": str(r.get("goal") or "")[:200],
                "conversation": str(plan.get("conversation") or ""), "step": nid,
                "label": str(n.get("title") or s.get("label") or nid)[:200],
                "entry": found.manifest.name if found is not None else entry,
                "route": str(s.get("route") or ""), "lead": str(s.get("lead") or ""), "began": str(last["start"]),
                "memory_mb": int(found.manifest.compute.memory_mb) if found is not None else None})
    return out


# Returns: GET /api/machines/map: {"machines": [{"id", "label", "standing" ("on" for this PC),
#   "room_mb" (the memory Haskap's steps may use there, or null), "taken_mb" (the most those at work
#   may use), "steps" (at_work's)}]}, this PC first.
def answer(state) -> dict:
    from harness.machines import beside, fit, registry

    try:
        added = registry.load()
    except Exception:  # noqa: BLE001 - unreadable settings: this PC alone
        added = []
    now = at_work(state)
    with ThreadPoolExecutor(max_workers=max(1, min(len(added), 16))) as pool:
        how = list(pool.map(standing, added))
    out = []
    for m, stands in zip([fit.this_pc(), *added], ["on", *how], strict=True):
        local = m.get("kind") == "local"
        key = "local" if local else str(m["id"])
        steps = sorted(now.get(key) or [], key=lambda s: s["began"])
        facts = m.get("facts") if isinstance(m.get("facts"), dict) else {}
        share = facts.get("share") if isinstance(facts.get("share"), dict) else {}
        room = beside.room_of(m)[0] if local else share.get("memory_mb") or facts.get("memory_mb")
        out.append({"id": registry.LOCAL_ID if local else key, "label": str(m.get("label") or key),
                    "standing": stands, "room_mb": room,
                    "taken_mb": sum(s["memory_mb"] or 0 for s in steps), "steps": steps})
    return {"machines": out}


__all__ = ("answer", "answers", "at_work", "standing")
