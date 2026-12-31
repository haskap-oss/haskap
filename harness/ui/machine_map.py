# harness/ui/machine_map.py
# Purpose: The map of the machines (Settings, Machines, "Open map"): this PC, each machine added to it,
#   whether each answers now, and every step of a run at work on each at this moment, with the room
#   Haskap has there and how much of it those steps may take. It is given twice: as the list a phone or
#   a screen reader has, and as the drawing (a Homelab Diagram project), made anew each time and never
#   kept. A machine answers when its SSH port takes a connection: nothing is sent and nobody logs in,
#   so it can be asked often. This PC's Linux VM is off until a step needs it, which is said, not
#   taken for a fault. When the map opens, what the machines have is read again (harness.machines.fresh).
# Used by: harness.ui.server (GET /api/machines/map, POST /api/machines/map/install and /fresh),
#   harness/ui/page/machine_map.js, tests/ui/test_machine_map.py, tests/ui/test_machine_map_chrome.py.
#
# Machine names and addresses are private: they are read here for the person's own page and never put
# in what a model is given.

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# How long to wait for a machine to take a connection, and how long an answer is kept.
ANSWER_SECONDS = 1.5
KEEP_SECONDS = 10.0
# How long the list of this PC's containers is kept before it is read again, in the background.
CONTAINERS_SECONDS = 10.0
# How the ids on the drawing start: a machine's card, and the box in it that its steps are shown in
# (known to machine_map_frame/frame.js too).
CARD = "machine-"
ZONE = "steps-"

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
    from harness.host import workflow as hw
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
        tries = hw.attempts(wf)
        nodes = {str(n.get("id")): n for n in wf.get("nodes") or [] if isinstance(n, dict)}
        for nid, times in step_time.runs_by_node(step_time.estimate._jsonl(folder / "audit.jsonl", events=step_time.RUNS)).items():
            last = times[-1] if times else {}
            if not last.get("start") or last.get("end"):
                continue
            entry = str(last.get("entry") or "")
            found = None
            with contextlib.suppress(ValueError):
                found = entries.get(entry)
            # (One of two attempts at a step is said by its step.)
            home = hw.step_of(tries, nid)
            s, n = steps.get(home) or {}, nodes.get(home) or {}
            key = str(last.get("machine") or "") or "local"
            out.setdefault("local" if key == registry.LOCAL_ID else key, []).append({
                "run_id": r["run_id"], "goal": str(r.get("goal") or "")[:200],
                "conversation": str(plan.get("conversation") or ""), "step": nid,
                "label": str(n.get("title") or s.get("label") or home)[:200],
                "entry": found.manifest.name if found is not None else entry,
                "route": str(s.get("route") or ""), "lead": str(s.get("lead") or ""), "began": str(last["start"]),
                "memory_mb": int(found.manifest.compute.memory_mb) if found is not None else None})
    return out


# Returns: Each machine and what runs on it: [{"id", "label", "standing" ("on" for this PC), "vm"
#   (whether it is this PC's Linux VM), "address" (how it is reached, "" for this PC), "how" ("SSH",
#   "Incus" or ""), "os", "facts" (its record's), "room_mb" (the memory Haskap's steps may use
#   there, or null), "taken_mb" (the most those at work may use), "steps" (at_work's)}], this PC
#   first.
def machines(state) -> list[dict]:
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
        ssh = m.get("ssh") if isinstance(m.get("ssh"), dict) else {}
        port = ssh.get("port") or 22
        room = beside.room_of(m)[0] if local else share.get("memory_mb") or facts.get("memory_mb")
        out.append({"id": registry.LOCAL_ID if local else key, "label": str(m.get("label") or key),
                    "standing": stands, "vm": bool(m.get("vm")),
                    "address": f"{ssh['host']}{'' if port == 22 else f':{port}'}" if ssh.get("host") else "",
                    "how": "" if local else "SSH" if m.get("kind") == "ssh" else "Incus",
                    "os": str(facts.get("os") or ""), "facts": facts, "room_mb": room,
                    "taken_mb": sum(s["memory_mb"] or 0 for s in steps), "steps": steps})
    return out


# ------------------------------------------------------------------ the drawing

# Returns: MiB in plain words ("64 GB", "938 GB", "1.8 TB").
def _size(mb) -> str:
    gb = float(mb) / 1024
    return f"{gb / 1024:.1f} TB" if gb >= 1024 else f"{gb:.0f} GB" if gb >= 10 else f"{round(gb, 1):g} GB"


# Returns: The name of this PC's processor ("" when its system does not say).
@functools.cache
def _processor() -> str:
    import platform

    with contextlib.suppress(OSError):
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("model name"):
                return " ".join(re.sub(r"\(R\)|\(TM\)", "", line.split(":", 1)[1].split("@")[0]).split())
    return platform.processor()


# Returns: The name of this PC's system ("Ubuntu 24.04 LTS", "Windows 11", "macOS 15.1").
@functools.cache
def _system() -> str:
    import platform

    with contextlib.suppress(OSError):
        return str(platform.freedesktop_os_release().get("PRETTY_NAME") or "")
    mac = platform.mac_ver()[0]
    return f"macOS {mac}" if mac else f"{platform.system()} {platform.release()}"


# Returns: This PC's hardware as pieces of the drawing: processor, memory, GPU (when it has one) and
#   the disk Haskap keeps its data on, its free space rounded so that it does not change all the time.
def _hardware_here() -> list[dict]:
    import os
    import shutil

    from harness import paths
    from harness.local_llm import hardware
    from harness.ui.words import tr

    cores, (gpu, gpu_mb) = tr("{n} cores", n=os.cpu_count() or 1), hardware.graphics()
    out = [{"icon": "glyph-cpu", "label": "CPU", **({"value": _processor(), "sub": cores} if _processor()
                                                        else {"value": cores})},
           {"icon": "glyph-ram", "label": "RAM", "value": _size(hardware.probe().memory_mb)}]
    if gpu:
        out.append({"icon": "glyph-gpu", "label": "GPU", "value": gpu, **({"sub": _size(gpu_mb)} if gpu_mb else {})})
    with contextlib.suppress(OSError):
        disk = shutil.disk_usage(paths.data_dir() if paths.data_dir().exists() else Path.home())
        free = disk.free / (1 << 30)
        free = round(free, -1) if free >= 100 else round(free)
        out.append({"icon": "glyph-ssd", "label": tr("Disk"), "value": _size(disk.total >> 20),
                    "sub": tr("{size} free", size=_size(free * 1024))})
    return out


# Returns: The hardware of a machine added to Haskap, from its last check (``facts``).
def _hardware(facts: dict) -> list[dict]:
    from harness.ui.words import tr

    gpu = facts.get("gpu") if isinstance(facts.get("gpu"), dict) else {}
    return [p for p in (
        {"icon": "glyph-cpu", "label": "CPU", "value": tr("{n} cores", n=facts["cpus"])}
        if facts.get("cpus") else None,
        {"icon": "glyph-ram", "label": "RAM", "value": _size(facts["memory_mb"])}
        if facts.get("memory_mb") else None,
        {"icon": "glyph-gpu", "label": "GPU", "value": str(gpu.get("name") or "GPU"),
         **({"sub": _size(gpu["memory_mb"])} if gpu.get("memory_mb") else {})} if gpu.get("present") else None,
        {"icon": "glyph-ssd", "label": tr("Disk"), "value": _size(facts["disk_mb"])}
        if facts.get("disk_mb") else None) if p]


# Returns: This PC's (this Mac's) own Linux VM once it is set up: {"id", "label", "standing",
#   "settings"}, or None.
def _linux_vm() -> dict | None:
    import sys

    from harness.machines import kvm_vm, local_vm, windows_vm

    vm = {"darwin": local_vm, "win32": windows_vm}.get(sys.platform, kvm_vm)
    try:
        st = vm.status()
    except Exception:  # noqa: BLE001 - a VM that cannot be read is not drawn
        return None
    if st.get("state") not in ("running", "stopped"):
        return None
    return {"id": vm.ID, "label": st["label"], "standing": "on" if st["state"] == "running" else "asleep",
            "settings": st.get("settings") or {}}


_BOXES: dict = {"at": 0.0, "list": [], "busy": False}


# Returns: Haskap's containers running in this PC's own Incus now (harness.machines.placement names
#   them hx-...): [{"name", "vm" (whether it is a virtual machine)}], as last read; read again in
#   the background when that is older than CONTAINERS_SECONDS. [] where this PC has no Incus.
def containers() -> list[dict]:
    from harness.machines import incus

    # Reads them.
    def read() -> None:
        got: list[dict] = []
        try:
            for i in json.loads(incus.run("list", incus.LOCAL_REMOTE + ":", "--format", "json", timeout=20).stdout):
                if str(i.get("name") or "").startswith("hx-") and i.get("status") == "Running":
                    got.append({"name": i["name"], "vm": i.get("type") == "virtual-machine"})
        except Exception:  # noqa: BLE001 - an Incus that does not answer shows none
            got = []
        with _LOCK:
            _BOXES.update(at=time.monotonic(), list=got, busy=False)

    if incus.local_socket() is None or incus.client() is None:
        return []
    with _LOCK:
        due = not _BOXES["busy"] and time.monotonic() - _BOXES["at"] > CONTAINERS_SECONDS
        if due:
            _BOXES["busy"] = True
        now = list(_BOXES["list"])
    if due:
        threading.Thread(target=read, name="machine-map-containers", daemon=True).start()
    return now


# Returns: The drawing (a Homelab Diagram project whose cards have no place yet: the frame lays them
#   out) and where a press leads: {"id" of a step's box, "run_id", "label"}. On it are this PC with
#   its hardware, its Linux VM (``vm``) and Haskap's containers (``boxes``), each machine added
#   (``found``) with how it is reached, and in each a box with the steps at work there and what they
#   may take of its room; a machine that does not answer, and a VM that sleeps, say so.
def drawing(found: list[dict], vm: dict | None, boxes: list[dict]) -> tuple[dict, list[dict]]:
    from harness.ui.words import tr

    nodes, cables, links = [], [], []

    # Puts the steps at work on machine ``m`` into box ``parent``.
    def steps(m: dict, parent: str) -> None:
        for s in m["steps"]:
            nid = "step-" + hashlib.sha256(f"{s['run_id']}/{s['step']}".encode()).hexdigest()[:12]
            nodes.append({"kind": "item", "id": nid, "parent": parent, "name": s["label"], "icons": ["glyph-app"],
                          "note": " · ".join(filter(None, (
                              s["entry"], tr("on the team of {agent}", agent=s["lead"]) if s["lead"] else s["route"])))})
            links.append({"id": nid, "run_id": s["run_id"], "label": s["label"]})

    for m in found:
        if m["vm"]:
            continue
        here, card, zone = m["id"] == "this-pc", CARD + m["id"], ZONE + m["id"]
        if here:
            nodes.append({"kind": "device", "id": card, "role": "workstation", "name": tr("This PC"), "type": tr("computer"),
                          "os": _system(), "icons": ["glyph-desktop"], "hardware": _hardware_here()})
        else:
            nodes.append({"kind": "device", "id": card, "role": "server", "name": m["label"], "type": tr("computer"),
                          "ip": m["address"], "os": m["os"], "icons": ["glyph-server"], "hardware": _hardware(m["facts"])})
            cables.append({"id": "way-" + m["id"], "kind": "tunnel", "a": {"node": CARD + "this-pc"}, "b": {"node": card},
                           "label": m["how"]})
        if m["steps"] or (here and boxes):
            room = tr("Steps may use {taken} of {room}", taken=_size(m["taken_mb"]), room=_size(m["room_mb"])) \
                if m["room_mb"] and m["taken_mb"] else ""
            said = " · ".join(filter(None, (tr("Running now"), room)))
        else:
            said = {"off": tr("Not answering"), "unchecked": tr("Not checked yet")}.get(
                m["standing"], tr("Nothing runs here now."))
        nodes.append({"kind": "zone", "id": zone, "parent": card, "name": said, "note": said, "columns": 1})
        if here and vm is not None:
            s = vm["settings"]
            nodes.append({"kind": "item", "id": CARD + vm["id"], "parent": zone, "type": "VM", "name": vm["label"],
                          "icons": ["glyph-server"], "note": " · ".join(filter(None, (
                              _size(s["memory_mb"]) if s.get("memory_mb") else "",
                              tr("{n} cores", n=s["cpus"]) if s.get("cpus") else "",
                              tr("starts when needed") if vm["standing"] == "asleep" else "")))})
            for machine in found:
                if machine["id"] == vm["id"]:
                    steps(machine, CARD + vm["id"])
        steps(m, zone)
        for b in boxes if here else []:
            nodes.append({"kind": "item", "id": "box-" + b["name"], "parent": zone, "name": b["name"],
                          "type": "VM" if b["vm"] else "CT", "icons": ["glyph-container"], "note": tr("Haskap's container")})
    return {"schemaVersion": 3, "meta": {"title": tr("Your machines")}, "nodes": nodes, "links": cables}, links


# ------------------------------------------------------------------ the page's requests

# Returns: GET /api/machines/map: {"machines": [machines()'s, without their records' facts], "app"
#   (harness.machines.map_app.state: whether the map can be drawn), "drawing": {"mark" and, when the
#   page does not have the one of that mark (``mark``) yet, "project" and "links" (drawing's)}}.
def answer(state, mark: str = "") -> dict:
    from harness.machines import map_app

    found = machines(state)
    project, links = drawing(found, _linux_vm(), containers())
    now = hashlib.sha256(json.dumps([project, links], sort_keys=True).encode()).hexdigest()[:16]
    return {"machines": [{k: v for k, v in m.items() if k != "facts"} for m in found], "app": map_app.state(),
            "drawing": {"mark": now, **({} if mark == now else {"project": project, "links": links})}}


# Starts getting the program that draws the map. Returns: {"ok": True, "app" (map_app.state's)}.
def install() -> dict:
    from harness.machines import map_app

    return {"ok": True, "app": map_app.start_install()}


# Starts reading again, in the background, what the machines added have, as the map opens
# (harness.machines.fresh: none that was checked just now, has a step at work or does not answer); the
# map shows it when it is next read. Returns: {"ok": True}.
def fresh(state) -> dict:
    from harness.machines import fresh as fresh_facts

    fresh_facts.start(set(at_work(state)), answers)
    return {"ok": True}


__all__ = ("answer", "answers", "at_work", "containers", "drawing", "fresh", "install", "machines", "standing")
