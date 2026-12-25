# tests/ui/test_machine_map.py
# Purpose: Machines on the page: the map on Settings, Machines (harness.ui.machine_map: which machines
#   answer, asked without logging in, this PC's VM asleep until it is needed, and the steps at work on
#   each), drawn in a real Chrome with a line to each machine, at desktop and phone width, light and
#   dark, and right to left; and the plan card's choice of the machine a route runs on.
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
from harness.machines import registry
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


# No line of the map goes through a card, and each ends at one.
LINES = """const box = document.querySelector('[data-part=machine-map]'), o = box.getBoundingClientRect();
    const cards = [...box.querySelectorAll('.mmap-card')].map(c => { const r = c.getBoundingClientRect(); return [r.left - o.left, r.top - o.top, r.right - o.left, r.bottom - o.top]; });
    return [...box.querySelectorAll('.mmap-lines path')].map(p => { const n = p.getTotalLength(); let hit = 0;
      for (let i = 0; i <= n; i += 3) { const q = p.getPointAtLength(i); if (cards.some(([l, t, r, b]) => q.x > l + 2 && q.x < r - 2 && q.y > t + 2 && q.y < b - 2)) hit++; }
      const e = p.getPointAtLength(n); return [hit, cards.slice(1).some(([l, t, r, b]) => e.x > l - 2 && e.x < r + 2 && e.y > t - 2 && e.y < b + 2)]; })"""


@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
def test_the_map_on_the_page(journey, tmp_path, machines):
    from tests.ui.test_entry_run_ui import _page
    from tests.ui.test_run_questions_ui import _running

    journey["state"].host_runs_root = tmp_path / "host-runs"
    d, _route = _run(tmp_path / "host-runs", "host-20261121-100000-dddddd")
    _on_lab(d)
    driver = _running(d)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/machines'; await until(() => document.querySelectorAll('[data-part=machine-map-card]').length === 4, 30000);"
                " await new Promise(r => setTimeout(r, 300)); return 1", timeout=60)
        got = page.js("""return [...document.querySelectorAll('[data-part=machine-map-card]')].map(c => [c.dataset.machine, c.dataset.standing, c.dataset.busy,
            [...c.querySelectorAll('[data-part=machine-map-step]')].map(a => a.innerText.replace(/\\n+/g, ' | '))])""")
        assert got == [["this-pc", "on", "1", ["scan it | gitleaks · route Sign-in API"]],
                       ["lab", "on", "1", ["Sign-in form | Superpowers · route Sign-in page"]],
                       ["nas", "off", "0", []], ["small", "on", "0", []]], got
        for w in (1280, 760, 390):
            page.size(w, 900)
            page.js("await new Promise(r => setTimeout(r, 300)); return 1")
            assert page.js(LINES) == [[0, True]] * 3, w
        _looks(page, "map", "[data-part=machine-map]")
        page.js("document.documentElement.dir = 'rtl'; dispatchEvent(new Event('resize')); return 1")
        _looks(page, "map-rtl", "[data-part=machine-map]")
        page.click("[data-machine=lab] [data-part=machine-map-step]")
        page.js(f"await until(() => location.hash.includes('{d.name}'), 10000); return 1")
        assert not page.errors, page.errors
    finally:
        page.close()
        driver.kill()
        driver.wait()


# The person moves a route on the plan card, and the graph's band names the machine.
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
        page.js("await until(() => document.querySelectorAll('#plan-card .g-route').length === 3, 60000); return 1", timeout=90)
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
            await until(() => !s.isConnected, 30000); wfChoose('graph'); await until(() => [...document.querySelectorAll('#plan-card .g-route')].some(b => /lab-box/.test(b.textContent)), 30000); wfChoose('text'); return 1""", timeout=60)
        steps = planner.get(v["id"])["plan"]
        assert [s.get("machine", "") for s in steps] == ["", "", "", "lab", "", ""] and steps[3]["placed_by"] == "you"
        assert page.js("return document.querySelectorAll('#plan-card [data-part=plan-step-place]')[2].value") == "lab"
        _looks(page, "plan-places", "#plan-card [data-part=plan-steps]")
        assert not page.errors, page.errors
    finally:
        page.close()
