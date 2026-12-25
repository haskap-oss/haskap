# tests/ui/test_machine_map.py
# Purpose: Machines on the page: the map of the machines (harness.ui.machine_map: which machines
#   answer, asked without logging in, this PC's VM asleep until it is needed, the steps at work on
#   each, and what is put on the drawing for them), and the list that takes the drawing's place, in a
#   real Chrome at desktop and phone width, light and dark, and right to left; and the plan card's
#   choice of the machine a route runs on. The drawing itself: tests/ui/test_machine_map_chrome.py.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots.
#
# The machines are records alone and the run is a folder with a stand-in process: nothing is reached.

from __future__ import annotations

import json
import socket
import types

import pytest

from harness.haskap_agents import planner
from harness.local_llm import hardware
from harness.machines import fresh, registry
from harness.ui import host_runs, machine_map
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_routes_ui import PLAN, _run

SHOTS = shots_folder("machines")
GB = 1024


# Returns: The record of a machine named ``label``.
def _machine(mid, label, **more):
    return {"id": mid, "remote": mid, "label": label, "project": "haskap", "state": "ready", "kind": "incus",
            "ssh": {"user": "ray", "host": f"{mid}.example.org", "port": 22},
            "facts": {"cpus": 16, "memory_mb": 64 * GB, "platform": "linux-x64", "arch": "x64",
                      "gpu": {"present": True, "name": "RTX 4090", "memory_mb": 24 * GB},
                      "share": {"memory_mb": 32 * GB, "cpus": 8, "disk_mb": 100 * GB, "instances": 4},
                      "used": {"memory_mb": 0, "cpus": 0, "disk_mb": 0, "instances": 0}}, **more}


LAB, NAS, SMALL = _machine("lab", "lab-box"), _machine("nas", "NAS in the hall"), _machine("small", "small-box")
SMALL["facts"]["share"]["memory_mb"] = GB


@pytest.fixture
def machines(monkeypatch):
    monkeypatch.setattr(registry, "load", lambda: [json.loads(json.dumps(m)) for m in (LAB, NAS, SMALL)])
    monkeypatch.setattr(machine_map, "answers", lambda host, port: not host.startswith("nas"))
    monkeypatch.setattr(fresh, "start", lambda busy, answers: [])


# Puts the page's working step of run folder ``d`` on machine lab, as its record says.
def _on_lab(d) -> None:
    rows = [json.loads(line) for line in (d / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    for r in rows:
        if r["event"] == "adapter_started" and r["state"] == "s4-superpowers":
            r["machine"] = "lab"
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_a_machine_answers_when_its_port_takes_a_connection():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert machine_map.answers("127.0.0.1", port)
    assert machine_map.answers("127.0.0.1", port), "kept for a few seconds"
    machine_map._SEEN.clear()
    assert not machine_map.answers("127.0.0.1", port)
    assert machine_map.standing({"ssh": {}}) == "unchecked"


def test_the_vm_is_asleep_until_a_step_needs_it(monkeypatch):
    from harness.machines import kvm_vm

    vm = {"id": "pc-linux-vm", "vm": "kvm", "ssh": {"host": "127.0.0.1", "port": 1}}
    monkeypatch.setattr(kvm_vm, "status", lambda: {"running": False})
    assert machine_map.standing(vm) == "asleep"
    monkeypatch.setattr(kvm_vm, "status", lambda: {"running": True})
    assert machine_map.standing(vm) == "on"


def test_the_map_has_each_step_at_work_where_it_runs(tmp_path, machines):
    from tests.ui.test_run_questions_ui import _running

    d, _route = _run(tmp_path, "host-20261121-100000-cccccc")
    _on_lab(d)
    state = types.SimpleNamespace(host_runs_root=tmp_path)
    driver = _running(d)
    try:
        here, lab, nas, _small = machine_map.answer(state)["machines"]
    finally:
        driver.kill()
        driver.wait()
    assert (here["id"], here["standing"]) == ("this-pc", "on")
    assert [(s["entry"], s["route"]) for s in here["steps"]] == [("gitleaks", "Sign-in API")]
    assert [(s["label"], s["route"], s["run_id"]) for s in lab["steps"]] == [("Sign-in form", "Sign-in page", d.name)]
    assert lab["room_mb"] == 32 * GB and lab["taken_mb"] == lab["steps"][0]["memory_mb"] > 0
    assert (nas["standing"], nas["steps"], nas["taken_mb"]) == ("off", [], 0)
    # Once the run stands still, nothing is at work.
    (d / "host" / "live.json").unlink()
    assert all(not m["steps"] for m in machine_map.answer(state)["machines"])


# Graphics that are not NVIDIA's are named from the system's own files.
def test_this_pcs_graphics_are_named(tmp_path):
    names, card = tmp_path / "pci.ids", tmp_path / "drm" / "card1" / "device"
    names.write_text("# names\n1002  AMD\n\t1586  Strix Halo [Radeon 8050S / Radeon 8060S]\n\t744c  Navi 31 [Radeon RX 7900 XTX]\n"
                     "\t\t1002 0e3b  A card\n\t7450  Other\n8086  Intel\n\t744c  Not this\n", encoding="utf-8")
    assert hardware._other_graphics(tmp_path / "drm", names) == ("", 0)
    hardware._other_graphics.cache_clear()
    card.mkdir(parents=True)
    (card / "vendor").write_text("0x1002\n")
    (card / "device").write_text("0x744c\n")
    (card / "mem_info_vram_total").write_text(str(24 * GB << 20))
    assert hardware._other_graphics(tmp_path / "drm", names) == ("AMD Radeon RX 7900 XTX", 24 * GB)
    (card / "device").write_text("0x1586\n")
    hardware._other_graphics.cache_clear()
    assert hardware._other_graphics(tmp_path / "drm", names)[0] == "AMD Strix Halo"
    (card / "device").write_text("0xffff\n")
    assert hardware._other_graphics(tmp_path / "drm", tmp_path / "none")[0] == "AMD"


# The map and this PC's line in the list name the same graphics, and the line says when steps cannot use them.
def test_the_map_and_the_list_name_the_same_graphics(monkeypatch, tmp_path):
    from harness.runtime import gpu
    from harness.ui import machines_routes

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))

    # Returns: (the map's tile of the GPU, the list's facts of it).
    def both(found, problem=""):
        monkeypatch.setattr(hardware, "graphics", lambda: found)
        monkeypatch.setattr(gpu, "problem", lambda: problem)
        here = machines_routes.answer(None)["machines"][0]
        return ([(t["value"], t.get("sub")) for t in machine_map._hardware_here() if t["label"] == "GPU"],
                [here.get(k) for k in ("gpu", "gpu_present", "gpu_memory_mb", "gpu_for_steps")])

    assert both(("AMD Strix Halo", GB)) == ([("AMD Strix Halo", "1 GB")], ["AMD Strix Halo", True, GB, True])
    assert both(("NVIDIA", 0), "no device") == ([("NVIDIA", None)], ["NVIDIA", True, None, False])
    assert both(("", 0), "no device") == ([], ["unknown", False, None, False])


def test_what_runs_is_drawn_inside_the_machine_it_runs_on():
    step = {"run_id": "r1", "step": "2", "label": "Sign-in form", "entry": "OpenCode", "route": "Sign-in page", "lead": ""}
    scan = {**step, "step": "3", "label": "Scan", "entry": "Gitleaks", "lead": "Critic"}
    # A machine as machine_map.machines gives it.
    def at(mid, stands="on", steps=(), vm=False):
        return {"id": mid, "label": mid, "standing": stands, "vm": vm, "address": "10.0.0.2", "how": "SSH", "os": "",
                "facts": {}, "room_mb": 32 * GB, "taken_mb": 4 * GB if steps else 0, "steps": list(steps)}
    found = [at("this-pc"), at("lab", steps=[step]), at("nas", "off"), at("pc-linux-vm", "asleep", [scan], True)]
    vm = {"id": "pc-linux-vm", "label": "Linux VM", "standing": "asleep", "settings": {"memory_mb": 4 * GB, "cpus": 2}}
    project, links = machine_map.drawing(found, vm, [{"name": "hx-1", "vm": False}])
    ids = {n["name"]: n["id"] for n in project["nodes"]}
    assert [(n["id"], n.get("parent")) for n in project["nodes"]] == [
        ("machine-this-pc", None), ("steps-this-pc", "machine-this-pc"), ("machine-pc-linux-vm", "steps-this-pc"),
        (ids["Scan"], "machine-pc-linux-vm"), ("box-hx-1", "steps-this-pc"),
        ("machine-lab", None), ("steps-lab", "machine-lab"), (ids["Sign-in form"], "steps-lab"),
        ("machine-nas", None), ("steps-nas", "machine-nas")]
    assert [(c["b"]["node"], c["label"]) for c in project["links"]] == [("machine-lab", "SSH"), ("machine-nas", "SSH")]
    said = {n["name"]: n.get("note") for n in project["nodes"] if n["kind"] == "item"}
    assert said["Sign-in form"] == "OpenCode · Sign-in page" and said["Scan"] == "Gitleaks · on the team of Critic"
    assert said["Linux VM"] == "4 GB · 2 cores · starts when needed"
    said = {n["id"]: n["note"] for n in project["nodes"] if n["kind"] == "zone"}
    assert said == {"steps-this-pc": "Running now", "steps-lab": "Running now · Steps may use 4 GB of 32 GB",
                    "steps-nas": "Not answering"}
    assert links == [{"id": ids["Scan"], "run_id": "r1", "label": "Scan"},
                     {"id": ids["Sign-in form"], "run_id": "r1", "label": "Sign-in form"}]


# A run names the machine the map is opened at only while it works with steps on another machine.
def test_a_run_points_to_the_map_while_it_is_on_other_machines(tmp_path, machines):
    from tests.ui.test_run_questions_ui import _running

    d, _route = _run(tmp_path, "host-20261121-100000-eeeeee")
    state = types.SimpleNamespace(host_runs_root=tmp_path)
    path = d / "host" / "workflow.json"
    driver = _running(d)
    try:
        assert host_runs.view(state, d.name)[1]["away"] == ""
        flow = json.loads(path.read_text(encoding="utf-8"))
        next(n for n in flow["nodes"] if n["id"] == "s4-superpowers")["machine"] = "lab"
        path.write_text(json.dumps(flow), encoding="utf-8")
        assert host_runs.view(state, d.name)[1]["away"] == "lab"
    finally:
        driver.kill()
        driver.wait()
    (d / "host" / "live.json").unlink()
    assert host_runs.view(state, d.name)[1]["away"] == ""


# Looks at the page for what is wider than it and takes its pictures, light and dark, at both widths.
def _looks(page, name: str, part: str) -> None:
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
        for w, h in ((1280, 900), (390, 844)):
            page.size(w, h)
            page.js(f"document.querySelector('{part}').scrollIntoView(); await new Promise(r => setTimeout(r, 400)); return 1")
            over = page.js("return document.documentElement.scrollWidth - innerWidth")
            assert over <= 1, (name, theme, w, over)
            if SHOTS.name:
                page.screenshot(SHOTS / f"{name}-{theme}-{w}.png", w)
    page.size(1280, 900)
    page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")


# What the page shows of each machine on the list.
LIST = """return [...document.querySelectorAll('[data-part=machine-map-card]')].map(c => [c.dataset.machine, c.dataset.standing,
    [...c.querySelectorAll('[data-part=machine-map-step]')].map(a => a.innerText.replace(/\\n+/g, ' | '))])"""


# Where the map cannot be drawn (its program did not come; a phone), the machines are a list.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
def test_the_list_takes_the_maps_place(journey, tmp_path, machines, monkeypatch):
    from harness.machines import map_app
    from tests.ui.test_entry_run_ui import _page
    from tests.ui.test_run_questions_ui import _running

    app = {"state": "not_installed", "error": "", "done": 0, "total": 1}
    asked = []

    # Stands in for the download, which fails.
    def fails():
        asked.append(1)
        app.update(state="failed", error="No connection.")
        return dict(app)

    monkeypatch.setattr(map_app, "state", lambda: dict(app))
    monkeypatch.setattr(map_app, "start_install", fails)
    journey["state"].host_runs_root = tmp_path / "host-runs"
    d, _route = _run(tmp_path / "host-runs", "host-20261121-100000-dddddd")
    _on_lab(d)
    path = d / "host" / "workflow.json"
    flow = json.loads(path.read_text(encoding="utf-8"))
    next(n for n in flow["nodes"] if n["id"] == "s4-superpowers")["machine"] = "lab"
    path.write_text(json.dumps(flow), encoding="utf-8")
    driver = _running(d)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/machines'; await until(() => document.getElementById('machine-map-open'), 30000); return 1", timeout=60)
        page.click("#machine-map-open")
        page.js("await until(() => document.querySelector('[data-part=machine-map-retry]'), 30000); return 1", timeout=60)
        assert page.js(LIST) == [["this-pc", "on", ["scan it | gitleaks · route Sign-in API"]],
                                 ["lab", "on", ["Sign-in form | Superpowers · route Sign-in page"]],
                                 ["nas", "off", []], ["small", "on", []]]
        said = page.js("return document.querySelector('[data-part=machine-map]').innerText")
        assert "The map could not be downloaded. No connection." in said and "ada@" not in said, said
        assert len(asked) == 1, "it is got without being asked for, once"
        page.click("[data-part=machine-map-retry]")
        page.js("await new Promise(r => setTimeout(r, 1500)); return 1")
        assert len(asked) == 2
        _looks(page, "map-list", "[data-part=machine-map]")
        page.js("document.documentElement.dir = 'rtl'; dispatchEvent(new Event('resize')); return 1")
        _looks(page, "map-list-rtl", "[data-part=machine-map]")
        # On a phone the list is the map: nothing is missing.
        page.size(390, 844)
        page.js("await until(() => !document.querySelector('[data-part=machine-map-retry]'), 5000); return 1")
        assert len(page.js(LIST)) == 4
        page.click("[data-machine=lab] [data-part=machine-map-step]")
        page.js(f"await until(() => location.hash.includes('{d.name}'), 10000); return 1")
        # The run, at work on a machine too, has the way back to the map.
        page.size(1280, 900)
        page.js("await until(() => document.querySelector('[data-part=ws-open][data-state=running]'), 30000); return 1", timeout=60)
        page.click("[data-part=ws-open]")
        page.js("await until(() => { const a = document.querySelector('[data-part=run-on-map]'); return a && a.offsetHeight; }, 20000); return 1", timeout=40)
        if SHOTS.name:
            page.screenshot(SHOTS / "run-link.png", 1280)
        page.click("[data-part=run-on-map] button")
        page.js("await until(() => document.querySelectorAll('[data-part=machine-map] [data-part=machine-map-card]').length === 4, 10000); return 1", timeout=20)
        assert d.name in page.js("return location.hash"), "the map is opened over the run"
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()


# The person moves a route on the plan card, and the graph names the machine.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_a_route_is_given_a_machine_on_the_plan_card(journey, tmp_path, monkeypatch, machines):
    from harness.entries import install
    from tests.haskap_agents.test_haskap_agents import CLAUDE as REF
    from tests.haskap_agents.test_haskap_agents import TASK, opener
    from tests.support import signin
    from tests.support.browser import Page

    monkeypatch.setattr(install, "installed", lambda entry: tmp_path)
    monkeypatch.setattr(host_runs, "connections_for", lambda m: [
        {"ref": REF, "route": "claude-code", "route_name": "Claude", "model": "claude-haiku-5-5",
         "connection": "claude_sub", "connection_name": "Claude plan", "works": True, "why": ""}])
    task = {**TASK, "alternatives": [], "plan": [{k: x for k, x in s.items() if k != "n"} for s in PLAN]}
    op, made = opener([[("call", "propose_task", task), ("text", "Here is a plan.")]])
    v = planner.first_turn(planner.create("Add sign-in", REF), op)
    assert not made[0].results[0]["isError"], made[0].results
    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey, f"/#planner/{v['id']}")
        page.js("await until(() => document.querySelectorAll('#plan-card .g-pname').length === 3, 60000); return 1", timeout=90)
        # Under the graph, a line for each, named; in words, on its step.
        needs = page.js("return [...document.querySelectorAll('#plan-card [data-part=plan-needs] > li')].map(r => [r.querySelector('b').innerText, r.querySelectorAll('[data-part=plan-step-place]').length])")
        assert len(needs) == 5 and all(n and k == 1 for n, k in needs), needs
        _looks(page, "plan-places-graph", "#plan-card [data-part=plan-workflow]")
        got = page.js("""wfChoose('text'); return [...document.querySelectorAll('#plan-card [data-part=plan-step-place]')].map(s => [(s.closest('.wf-route') || {dataset: {}}).dataset.route || '',
            s.value, [...s.options].map(o => [o.textContent, o.disabled])])""")
        # One for each step or route, on its first step.
        assert [(r, at) for r, at, _o in got] == [("", "local"), ("Sign-in API", "local"), ("Sign-in page", "local"),
                                                  ("Docs", "local"), ("", "local")], got
        assert got[2][2][0] == ["This PC", False] and got[2][2][1] == ["lab-box", False], got[2]
        assert got[2][2][3] == ["small-box (too little memory)", True], got[2]
        page.js("""const s = document.querySelectorAll('#plan-card [data-part=plan-step-place]')[2];
            s.value = 'lab'; s.dispatchEvent(new Event('change'));
            await until(() => !s.isConnected, 30000); wfChoose('graph'); await until(() => [...document.querySelectorAll('#plan-card .g-pname')].some(b => /lab-box/.test(b.textContent)), 30000); wfChoose('text'); return 1""", timeout=60)
        steps = planner.get(v["id"])["plan"]
        assert [s.get("machine", "") for s in steps] == ["", "", "", "lab", "", ""] and steps[3]["placed_by"] == "you"
        assert page.js("return document.querySelectorAll('#plan-card [data-part=plan-step-place]')[2].value") == "lab"
        _looks(page, "plan-places", "#plan-card [data-part=plan-steps]")
        assert not page.errors, page.errors
    finally:
        page.close()
