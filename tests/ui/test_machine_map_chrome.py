# tests/ui/test_machine_map_chrome.py
# Purpose: The map of the machines in a real Chrome, a pop-up drawn by the pinned Homelab Diagram editor
#   itself (harness/ui/page/machine_map.js, harness/ui/machine_map_frame/): opened and closed as the
#   page's dialogs are; this PC alone, in a pop-up no larger than it needs; machines with steps at work,
#   put on and taken off as they come and go without the drawing being opened again; a press on a step
#   opening its run and one on a machine its details; opened from a run at its machine; the theme changed
#   while it is open; nothing fetched from outside, nothing read once it is closed; the list where the
#   map cannot be drawn; what the machines have read again once as it opens; and the computers of the person's
#   SSH settings, offered in Settings and from the map.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots.
#
# The machines are records alone and the runs are folders with a stand-in process: nothing is reached.
# The editor is the pinned one, taken from the toolchains folder HASKAP_TEST_MAP names (where
# `HASKAP_TOOLCHAINS=<folder> ./setup.sh install machine-map` put it: a test reaches nothing outside);
# without it they are skipped.

from __future__ import annotations

import json
import os
import re
import shutil
import types
import urllib.request

import pytest
from websockets.sync import client as ws_client

from harness.compute import resources
from harness.local_llm import hardware
from harness.machines import fresh, map_app, registry, ssh_config
from harness.ui import machine_map
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder

SHOTS = shots_folder("popup")
GB = 1024
pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
MAP = "[data-part=machine-map]"


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    root, old = os.environ.get("HASKAP_TEST_MAP", ""), os.environ.get("HASKAP_TOOLCHAINS")
    os.environ["HASKAP_TOOLCHAINS"] = root or str(tmp_path_factory.mktemp("no-map"))
    try:
        found = map_app.find()
    finally:
        if old is None:
            os.environ.pop("HASKAP_TOOLCHAINS", None)
        else:
            os.environ["HASKAP_TOOLCHAINS"] = old
    if found is None:
        pytest.skip("the map's program is not here: HASKAP_TEST_MAP names no toolchains folder that holds it")
    return found


# Returns: The record of a machine named ``label``.
def _machine(mid, label, **more):
    return {"id": mid, "remote": mid, "label": label, "project": "haskap", "state": "ready", "kind": "ssh",
            "ssh": {"user": "ada", "host": "192.168.1." + str(20 + len(mid)), "port": 22},
            "facts": {"cpus": 16, "memory_mb": 64 * GB, "platform": "linux-x64", "arch": "x64", "os": "Debian 13",
                      "disk_mb": 900 * GB, "gpu": {"present": True, "name": "RTX 4090", "memory_mb": 24 * GB},
                      "share": {"memory_mb": 32 * GB, "cpus": 8, "disk_mb": 100 * GB, "instances": 4}}, **more}


# Returns: A step at work, as machine_map.at_work gives it.
def _step(run, step, label, entry, route="", mb=4 * GB, lead=""):
    return {"run_id": run, "goal": "People can sign in", "conversation": "", "step": step, "label": label, "entry": entry,
            "route": route, "lead": lead, "began": "2026-12-24T10:00:0" + step, "memory_mb": mb}


# The computer the page shows: ``world.machines`` are added to it, ``world.work`` is what runs where, and
# ``world.vm`` its Linux VM; each may be changed while the page is open. ``world.fresh`` counts how often what
# the machines have was asked for again.
@pytest.fixture
def world(journey, program, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    w = types.SimpleNamespace(machines=[], work={}, vm=None, journey=journey, off=set(), fresh=[])
    monkeypatch.setattr(fresh, "start", lambda busy, answers: w.fresh.append(sorted(busy)))
    monkeypatch.setattr(map_app, "find", lambda: program)
    monkeypatch.setattr(registry, "load", lambda: json.loads(json.dumps(w.machines)))
    monkeypatch.setattr(machine_map, "answers", lambda host, port: host not in w.off)
    monkeypatch.setattr(machine_map, "at_work", lambda state: json.loads(json.dumps(w.work)))
    monkeypatch.setattr(machine_map, "_linux_vm", lambda: w.vm)
    monkeypatch.setattr(machine_map, "containers", list)
    monkeypatch.setattr(machine_map, "_system", lambda: "Ubuntu 24.04 LTS")
    monkeypatch.setattr(machine_map, "_processor", lambda: "AMD Ryzen 9 9950X")
    monkeypatch.setattr(resources, "_memory_mb", lambda: 64 * GB)
    monkeypatch.setattr(hardware, "graphics", lambda: ("NVIDIA RTX 4080", 16 * GB))
    monkeypatch.setattr(shutil, "disk_usage", lambda path: types.SimpleNamespace(total=938 << 30, used=528 << 30, free=410 << 30))
    return w


# The page signed in, and the frame's own document (a target of its own: its origin is opaque).
class Look:
    def __init__(self, world, tmp_path):
        from tests.ui.test_entry_run_ui import _page

        self.page = _page(world.journey, tmp_path)
        self.page.size(1280, 1000)

    # Opens Settings, Machines and the map from it, and waits until it is drawn.
    def open(self):
        self.page.js("location.hash = '#settings/machines'; await until(() => document.getElementById('machine-map-open'), 20000); return 1", timeout=40)
        self.page.click("#machine-map-open")
        self.drawn()

    # Waits until the map is drawn, with ``steps`` of them on it when given.
    def drawn(self, steps=None):
        want = "f.dataset.ready === '1'" + (f" && f.dataset.steps === '{steps}'" if steps is not None else "")
        self.page.js(f"await until(() => {{ const f = document.querySelector('{MAP} iframe'); return f && {want}; }}, 30000); return 1", timeout=60)
        if steps is not None:
            self.frame(f"await until(() => document.querySelectorAll('#haskap-links button').length === {steps} && !document.getElementById('haskap-cover')); return 1")
        # (Until the browser has put the frame's picture on the screen, a moment after the page asked for it, it gives a press there to
        #  the page and not to the frame. Nobody presses what they do not see yet: the pointer rests on the map's edge until the map feels it.)
        for _ in range(300):
            left, top = self.page.js(f"const r = document.querySelector('{MAP} iframe').getBoundingClientRect(); return [r.left, r.top]")
            self.page.call("Input.dispatchMouseEvent", type="mouseMoved", x=left + 3, y=top + 3, buttons=0, button="none")
            if self.frame("return document.documentElement.matches(':hover')"):
                return
        raise AssertionError("the map never felt the pointer")

    # Presses the point ``at`` of the window.
    def press(self, at):
        self.drag(at, at)

    # Returns: What ``body`` returns in the frame's document.
    def frame(self, body: str, timeout: float = 40):
        from tests.support import browser

        found = [t for t in json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.page.port}/json"))
                 if t["type"] == "iframe" and "/map-frame/" in t["url"]]
        assert len(found) == 1, found
        with ws_client.connect(found[0]["webSocketDebuggerUrl"], max_size=None) as ws:
            ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {
                "expression": f"(async () => {{ {browser._UNTIL} {body} }})()", "awaitPromise": True, "returnByValue": True}}))
            while True:
                m = json.loads(ws.recv(timeout=timeout))
                if m.get("id") == 1:
                    r = m["result"]
                    assert "exceptionDetails" not in r, r["exceptionDetails"]["exception"].get("description")
                    return r["result"].get("value")

    # Drags the mouse from ``a`` to ``b`` (points of the window).
    def drag(self, a, b):
        for what, (x, y), held in (("mouseMoved", a, 0), ("mousePressed", a, 1), ("mouseMoved", [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], 1),
                                   ("mouseMoved", b, 1), ("mouseReleased", b, 0)):
            self.page.call("Input.dispatchMouseEvent", type=what, x=x, y=y, buttons=held, clickCount=1,
                           button="none" if what == "mouseMoved" and not held else "left")

    # Returns: The middle of what ``found`` (an expression in the frame) gives, as a point of the window.
    def at(self, found: str):
        x, y = self.frame(f"await until(() => {found}); const r = ({found}).getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]")
        left, top = self.page.js(f"const r = document.querySelector('{MAP} iframe').getBoundingClientRect(); return [r.left, r.top]")
        return [left + x, top + y]

    # Returns: How large the smallest words of the map are on the screen (px).
    def print(self) -> float:
        return self.frame("""const k = +/scale\\(([-\\d.e]+)\\)/.exec(document.querySelector('.viewport').getAttribute('transform'))[1];
            return k * Math.min(...[...document.querySelectorAll('.viewport text')].filter(t => t.getBBox().width).map(t => parseFloat(getComputedStyle(t).fontSize)))""")

    # Returns: The place of each card on the map: {id: [left, top, right, bottom]} in the frame.
    def cards(self) -> dict:
        return self.frame("""return Object.fromEntries([...document.querySelectorAll('.viewport > g[data-node]')].map(g => { const r = g.getBoundingClientRect();
            return [g.dataset.node, [r.left, r.top, r.right, r.bottom]]; }))""")

    # Returns: The place of the pop-up in the window: [left, top, width, height].
    def box(self) -> list:
        return self.page.js(f"const r = document.querySelector('{MAP}').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]")

    # Takes the picture ``name`` of the window as it is seen, when pictures are asked for.
    def shot(self, name: str):
        if SHOTS.name:
            self.page.js("await new Promise(r => setTimeout(r, 500)); return 1")
            self.page.shot(SHOTS / f"{name}.png")


@pytest.fixture
def look(world, tmp_path):
    it = Look(world, tmp_path)
    yield it
    it.page.close()


WORDS = "return document.querySelector('svg.canvas').textContent"


# Whether the pop-up is open, and where the focus is.
OPEN = f"return [!!document.querySelector('{MAP}'), document.activeElement.id || document.activeElement.dataset.part || '']"


def test_this_pc_alone_in_the_large_pop_up(world, look):
    look.page.js("location.hash = '#settings/machines'; await until(() => document.getElementById('machine-map-open'), 20000); return 1", timeout=40)
    look.page.js("await new Promise(r => setTimeout(r, 500)); return 1")
    assert look.page.js("return document.querySelectorAll('[data-part^=machine-map], .mmap').length") == 0, "the page has the button alone"
    # The list names the graphics the map does.
    row = look.page.js("return document.getElementById('machine-this-pc').innerText")
    assert "NVIDIA RTX 4080 · 16 GB" in row, row
    look.shot("settings")
    look.open()
    said = look.frame(WORDS)
    assert "This PC" in said and "AMD Ryzen 9 9950X" in said and "Ubuntu 24.04 LTS" in said, said
    assert "Nothing runs here now." in said and look.print() >= 10.7
    look.shot("this-pc-alone")
    # A large window, and the one machine large in its middle, all seen.
    left, top, right, bottom = look.cards()["machine-this-pc"]
    x, y, w, h = look.box()
    assert w >= 1100 and h >= 800 and left >= 0 and top >= 0 and right <= w and bottom <= h, (look.box(), look.cards())
    assert abs((left + right) / 2 - w / 2) < 3 and right - left > 0.6 * w, (look.box(), look.cards())
    # As the page's dialogs: Tab stays in it, also from the drawing, and Escape, its cross and a press outside close it.
    assert look.page.js(OPEN) == [True, "pop-close"]
    for _ in range(4):
        look.page.press("Tab")
        assert look.page.js(f"return document.querySelector('{MAP}').contains(document.activeElement)")
    look.press([x + w / 2, y + h - 12])
    look.page.press("Tab")
    look.page.js("await until(() => document.activeElement.dataset.part === 'pop-close', 5000); return 1")
    for close in (lambda: look.page.press("Escape"), lambda: look.page.click(f"{MAP} [data-part=pop-close]"), lambda: look.press([8, 8]),
                  lambda: (look.press([x + w / 2, y + h - 12]), look.page.press("Escape"))):
        close()
        look.page.js(f"await until(() => !document.querySelector('{MAP}'), 5000); return 1")
        assert look.page.js(OPEN) == [False, "machine-map-open"], "the focus is given back"
        look.page.click("#machine-map-open")
        look.drawn()
    # It is read while it is open and not once it is closed.
    count = "return performance.getEntriesByType('resource').filter(r => r.name.includes('/api/machines/map')).length"
    before = look.page.js(count)
    look.page.js(f"await until(() => performance.getEntriesByType('resource').filter(r => r.name.includes('/api/machines/map')).length > {before}, 12000); return 1")
    look.page.press("Escape")
    before = look.page.js("await new Promise(r => setTimeout(r, 1000)); " + count)
    assert look.page.js("await new Promise(r => setTimeout(r, 7000)); " + count) == before
    assert not look.page.errors, look.page.errors


# The pop-up has one size from its first moment on: while Haskap's animation shows that it opens, once the map is there, as steps
# come and go, and as the view is moved, enlarged and fitted, which moves only the map in it.
def test_the_pop_up_never_changes_its_size(world, look):
    look.page.js("location.hash = '#settings/machines'; await until(() => document.getElementById('machine-map-open'), 20000); return 1", timeout=40)
    look.page.js(f"""window.sizes = new Set(); window.waits = [];
        const see = () => {{ const s = document.querySelector('{MAP}'); if (s) {{ const r = s.getBoundingClientRect(); sizes.add([r.left, r.top, r.width, r.height].map(Math.round).join()); }}
          const w = s && s.querySelector('.mmap-say'); if (w && w.textContent) {{ const a = w.querySelector('[data-part=loading] .ui-arc'), b = a && a.getBoundingClientRect(), m = s.querySelector('.mmap').getBoundingClientRect();
            waits.push(!!a && Math.abs(b.left + b.width / 2 - m.left - m.width / 2) < 2); }}
          requestAnimationFrame(see); }}; see(); return 1""")
    look.page.click("#machine-map-open")
    look.page.js(f"await until(() => document.querySelector('{MAP} [data-part=loading]'), 5000); return 1")
    look.shot("opening")
    look.drawn(0)
    assert look.page.js("return [waits.length > 0, waits.every(Boolean)]") == [True, True], "it waits with the animation, in the middle"
    assert look.page.js(f"return document.querySelector('{MAP} .mmap-say').textContent") == ""
    _busy(world)
    look.drawn(3)
    fitted = look.cards()
    _x, _y, w, h = look.box()
    assert all(b[0] >= 0 and b[1] >= 0 and b[2] <= w and b[3] <= h for b in fitted.values()), (fitted, w, h)
    look.shot("busy")
    for _ in range(3):
        look.page.click(f"{MAP} [data-part=machine-map-zoom] button:last-child")
    left, top = look.page.js(f"const r = document.querySelector('{MAP} iframe').getBoundingClientRect(); return [r.left, r.top]")
    look.drag([left + 30, top + 300], [left + 330, top + 420])
    look.page.js("await new Promise(r => setTimeout(r, 900)); return 1")
    assert any(abs(a - b) > 40 for k in fitted for a, b in zip(look.cards()[k], fitted[k], strict=True)), "the person moved it"
    # Fit brings all of it back into view.
    look.page.click(f"{MAP} [data-part=machine-map-zoom] button:nth-child(2)")
    look.page.js("await new Promise(r => setTimeout(r, 900)); return 1")
    assert all(abs(a - b) < 2 for k in fitted for a, b in zip(look.cards()[k], fitted[k], strict=True)), (fitted, look.cards())
    # Fewer steps, and the list in the drawing's place: still the same window.
    world.work = {}
    look.drawn(0)
    look.frame("const d = document.createElement('div'); d.className = 'boot-problem'; document.body.append(d); return 1")
    look.page.js(f"await until(() => document.querySelector('{MAP}').innerText.includes('too old'), 5000); return 1")
    assert len(look.page.js("return [...sizes]")) == 1, look.page.js("return [...sizes]")
    assert not look.page.errors, look.page.errors


# Two machines and this PC's VM with steps on two of them.
def _busy(world):
    world.machines = [_machine("lab", "lab-box"), _machine("attic", "attic-server"),
                      {**_machine("pc-linux-vm", "This PC's Linux VM"), "vm": "kvm"}]
    world.vm = {"id": "pc-linux-vm", "label": "This PC's Linux VM", "standing": "on", "settings": {"memory_mb": 4 * GB, "cpus": 2}}
    world.work = {"local": [_step("run-1", "1", "Shape of the sign-in", "Superpowers")],
                  "lab": [_step("run-1", "2", "Sign-in form", "OpenCode", "Sign-in page"),
                          _step("run-1", "3", "Look for secrets in the change", "Gitleaks", "Sign-in API", 1 * GB)]}


# Returns: Whether two transforms of the view are the same to half a pixel.
def _near(a, b):
    (a, b) = ([float(x) for x in re.findall(r"-?[\d.]+", t)] for t in (a, b))
    return all(abs(x - y) < (0.5 if i < 2 else 0.001) for i, (x, y) in enumerate(zip(a, b, strict=True)))


def test_steps_come_and_go_where_they_run(world, look):
    _busy(world)
    look.open()
    look.drawn(3)
    look.shot("two-machines-three-steps")
    said = look.frame(WORDS)
    assert all(t in said for t in ("lab-box", "attic-server", "Running now", "Sign-in form", "Gitleaks")), said
    assert look.print() >= 10.7, "its small print is read without zooming"
    # Each step is a press of its own, over its box.
    on_top = look.frame("""return [...document.querySelectorAll('#haskap-links button')].map(b => { const r = b.getBoundingClientRect();
        return [b.title, document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === b, Math.round(r.width) > 20]; })""")
    assert on_top == [["Shape of the sign-in", True, True], ["Sign-in form", True, True], ["Look for secrets in the change", True, True]]
    # A machine's details open over the map, a VM's own when it is the VM that is pressed.
    for name, words in (("attic-server", "attic-server"), ("This PC's Linux VM", "This PC's Linux VM")):
        look.press(look.at(f"[...document.querySelectorAll('svg.canvas text')].find(t => t.textContent.includes({json.dumps(name)}))"))
        look.page.js("await until(() => document.querySelector('[data-part=machine-details]'), 5000); return 1")
        assert look.page.js("return document.querySelector('[data-part=machine-details] h3').textContent") == words
        look.page.press("Escape")
        assert look.page.js(f"return [!!document.querySelector('[data-part=machine-details]'), !!document.querySelector('{MAP}')]") == [False, True]
    # One ends, one machine stops answering: the same drawing says so, where the person left it.
    look.page.js(f"document.querySelector('{MAP} iframe').kept = 1; return 1")
    x, y = look.page.js(f"const r = document.querySelector('{MAP} iframe').getBoundingClientRect(); return [r.left + 20, r.top + 30]")
    view = "return document.querySelector('.viewport').getAttribute('transform')"
    before = look.frame(view)
    look.page.click("[data-part=machine-map-zoom] button:nth-child(3)")
    look.drag([x, y], [x + 60, y + 20])
    moved = look.frame(view)
    assert moved != before, "a drag moves the view"
    assert look.page.js("return !document.querySelector('[data-part=machine-details]')"), "and is no press"
    look.page.call("Input.dispatchMouseEvent", type="mouseWheel", x=x + 200, y=y + 100, deltaX=0, deltaY=-200)
    look.frame(f"await until(() => (() => {{ {view} }})() !== {json.dumps(moved)}); return 1")
    look.page.js("await new Promise(r => setTimeout(r, 400)); return 1")
    moved = look.frame(view)
    world.work["lab"].pop()
    world.off.add(world.machines[1]["ssh"]["host"])
    look.drawn(2)
    look.frame("await until(() => document.querySelector('svg.canvas').textContent.includes('Not answering')); return 1")
    assert "Gitleaks" not in look.frame(WORDS)
    assert _near(look.frame(view), moved), "the view stays where the person put it"
    # What Haskap knows of a machine changes in place too.
    world.machines[0]["facts"]["os"] = "Debian 14"
    look.frame("await until(() => document.querySelector('svg.canvas').textContent.includes('Debian 14')); return 1")
    world.work, world.vm = {}, {**world.vm, "standing": "asleep"}
    look.drawn(0)
    look.frame("await until(() => document.querySelector('svg.canvas').textContent.includes('starts when needed')); return 1")
    assert "Running now" not in look.frame(WORDS)
    assert look.page.js(f"return document.querySelector('{MAP} iframe').kept") == 1, "it was not opened anew"
    world.work = {"lab": [_step("run-7", "2", "Sign-in form", "OpenCode")]}
    look.drawn(1)
    # Fit: all of it is seen again.
    look.page.click("[data-part=machine-map-zoom] button:nth-child(2)")
    look.page.js("await new Promise(r => setTimeout(r, 1500)); return 1")
    _x, _y, w, h = look.box()
    assert all(b[0] >= 0 and b[1] >= 0 and b[2] <= w and b[3] <= h for b in look.cards().values()), look.cards()
    look.press(look.at("document.querySelector('#haskap-links button')"))
    look.page.js(f"await until(() => location.hash === '#entryrun/run-7' && !document.querySelector('{MAP}'), 5000); return 1")
    assert not look.page.errors, look.page.errors


# Returns: Whether the cards ``at`` (Look.cards) are apart from each other.
def _apart(at):
    boxes = list(at.values())
    return not any(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3] for i, a in enumerate(boxes) for b in boxes[i + 1:])


# Many machines, also in a small window: all of them are in view at once, and Fit gives that view back; opened at a machine, that one is
# at a size that is read; and in a larger window all of them are.
def test_many_machines_are_all_in_view(world, look):
    world.machines = [_machine("m" * (i + 1), name) for i, name in enumerate(("lab-box", "attic-server", "hall-nas", "render-1"))]
    world.off.add(world.machines[2]["ssh"]["host"])
    world.work = {"local": [_step("run-1", "1", "Shape of the sign-in", "Superpowers")],
                  "m": [_step("run-1", "2", "Sign-in form", "OpenCode", "Sign-in page"), _step("run-1", "3", "Scan", "Gitleaks", "", GB)],
                  "mmmm": [_step("run-1", str(i), f"Part {i}", "OpenCode", "Pages", GB) for i in range(4, 7)]}
    look.page.size(1000, 700)
    look.open()
    look.drawn(6)
    look.shot("five-machines-small-window")
    at, (_x, _y, w, h) = look.cards(), look.box()
    assert len(at) == 5 and _apart(at) and all(b[0] >= 0 and b[1] >= 0 and b[2] <= w and b[3] <= h for b in at.values()), (at, w, h)
    look.page.click(f"{MAP} [data-part=machine-map-zoom] button:last-child")
    look.page.js("await new Promise(r => setTimeout(r, 900)); return 1")
    assert look.cards() != at
    look.page.click(f"{MAP} [data-part=machine-map-zoom] button:nth-child(2)")
    look.page.js("await new Promise(r => setTimeout(r, 900)); return 1")
    assert all(abs(a - b) < 2 for k in at for a, b in zip(look.cards()[k], at[k], strict=True)), (at, look.cards())
    look.page.press("Escape")
    look.page.js("openMachineMap('mmmm'); return 1")
    look.drawn(6)
    left, top, right, bottom = look.cards()["machine-mmmm"]
    assert left >= 0 and top >= 0 and right <= w and bottom <= h - 60 and look.print() >= 10.7, look.cards()
    assert look.frame("""return [...document.querySelectorAll('svg.canvas [data-node^=machine-]')].filter(g => getComputedStyle(g.querySelector('path')).strokeWidth === '4px')
        .map(g => g.dataset.node)""") == ["machine-mmmm"]
    look.shot("opened-at-a-machine")
    # The window becomes larger: they are laid out for it, side by side, and all read at once.
    look.page.size(1920, 1080)
    look.page.js("await new Promise(r => setTimeout(r, 2500)); return 1")
    at, (x, y, w, h) = look.cards(), look.box()
    assert x >= 0 and y >= 0 and x + w <= 1920 and y + h <= 1080, look.box()
    assert _apart(at) and all(b[0] >= 0 and b[1] >= 0 and b[2] <= w and b[3] <= h for b in at.values()), (at, w, h)
    assert look.print() >= 9
    look.page.press("Escape")
    look.page.js("openMachineMap(); return 1")
    look.drawn(6)
    look.shot("five-machines")
    assert not look.page.errors, look.page.errors


# A run with a step on another machine has a link that opens the map over it, at that machine.
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
def test_a_run_opens_the_map_at_its_machine(world, look, tmp_path):
    from tests.ui.test_routes_ui import _run
    from tests.ui.test_run_questions_ui import _running

    world.machines = [_machine("attic", "attic-server"), _machine("lab", "lab-box")]
    world.journey["state"].host_runs_root = tmp_path / "host-runs"
    d, _route = _run(tmp_path / "host-runs", "host-20261121-100000-ffffff")
    path = d / "host" / "workflow.json"
    flow = json.loads(path.read_text(encoding="utf-8"))
    next(n for n in flow["nodes"] if n["id"] == "s4-superpowers")["machine"] = "lab"
    path.write_text(json.dumps(flow), encoding="utf-8")
    world.work = {"lab": [_step(d.name, "2", "Sign-in form", "Superpowers", "Sign-in page")]}
    driver = _running(d)
    try:
        look.page.js(f"location.hash = '#entryrun/{d.name}'; await until(() => document.querySelector('[data-part=ws-open][data-state=running]'), 30000); return 1", timeout=60)
        look.page.click("[data-part=ws-open]")
        look.page.js("await until(() => { const a = document.querySelector('[data-part=run-on-map]'); return a && a.offsetHeight; }, 20000); return 1", timeout=40)
        look.shot("run-link")
        look.page.click("[data-part=run-on-map] button")
        look.drawn(1)
        assert look.frame("return getComputedStyle(document.querySelector('svg.canvas [data-node=machine-lab] path')).strokeWidth") == "4px"
        look.shot("opened-from-a-run")
        look.press(look.at("document.querySelector('#haskap-links button')"))
        look.page.js(f"await until(() => !document.querySelector('{MAP}'), 5000); return 1")
        assert d.name in look.page.js("return location.hash")
        assert not look.page.errors, look.page.errors
    finally:
        driver.kill()
        driver.wait()


def test_the_map_wears_the_theme_and_asks_nothing_of_the_outside(world, look):
    _busy(world)
    look.open()
    look.drawn(3)
    asked = "return performance.getEntriesByType('resource').map(r => new URL(r.name).host).filter(h => h && h !== location.host)"
    assert look.frame(asked) == []
    paper = "return getComputedStyle(document.querySelector('svg.canvas')).backgroundColor"
    light = look.frame(paper)
    look.page.js(f"document.querySelector('{MAP} iframe').kept = 1; return 1")
    look.page.js("applyTheme('dark'); return 1")
    look.frame(f"await until(() => (() => {{ {paper} }})() !== {json.dumps(light)}); return 1")
    look.shot("dark")
    look.page.js("window.HaskapAppearance.choose('blueprint'); return 1")
    want = look.page.js("const c = window.HaskapAppearance.inUse().background; return `rgb(${[1, 3, 5].map(i => parseInt(c.slice(i, i + 2), 16)).join(', ')})`")
    look.frame(f"await until(() => (() => {{ {paper} }})() === {json.dumps(want)}); return 1")
    look.shot("coloured-theme")
    look.page.js("applyTheme('light'); document.documentElement.dir = 'rtl'; return 1")
    look.shot("right-to-left")
    assert look.page.js("return document.documentElement.scrollWidth - innerWidth") <= 1
    assert look.page.js(f"return document.querySelector('{MAP} iframe').kept") == 1, "it was not opened anew"
    assert not look.page.errors, look.page.errors


def test_the_list_is_there_for_a_phone_an_old_browser_and_a_screen_reader(world, look):
    _busy(world)
    look.open()
    look.drawn(3)
    # With the drawing on screen the list is there for a screen reader, and shown once the keyboard is in it.
    assert look.page.js(f"return [document.querySelector('{MAP} iframe').getAttribute('aria-hidden'), document.querySelectorAll('{MAP} [data-part=machine-map-step]').length]") == ["true", 3]
    look.page.js(f"document.querySelector('{MAP} [data-part=machine-map-step]').focus(); return 1")
    assert look.page.js(f"return document.querySelector('{MAP} [data-part=machine-map-list]').getBoundingClientRect().height > 100")
    look.page.js(f"document.querySelector('{MAP} [data-part=pop-close]').focus(); return 1")
    for w, name in ((390, "phone"), (1280, "")):
        look.page.size(w, 844)
        look.page.js(f"await until(() => !!document.querySelector('{MAP} iframe') === {json.dumps(w > 700)}, 20000); return 1")
        assert look.page.js("return document.documentElement.scrollWidth - innerWidth") <= 1
        if name:
            look.shot(name)
            # A list longer than the window is scrolled to its end.
            look.page.size(w, 420)
            look.page.js(f"document.querySelector('{MAP} [data-machine=attic]').scrollIntoView({{block: 'end'}}); return 1")
            assert look.page.js(f"const r = document.querySelector('{MAP} [data-machine=attic]').getBoundingClientRect(); "
                                "return [r.top >= 0 && r.bottom <= innerHeight, r.top]")[0]
    look.drawn(3)
    # The editor says that this browser is too old for it: the list, with why.
    look.frame("const d = document.createElement('div'); d.className = 'boot-problem'; document.body.append(d); return 1")
    look.page.js(f"await until(() => document.querySelector('{MAP}').innerText.includes('This browser is too old to draw the map.'), 5000); return 1")
    assert look.page.js(f"return document.querySelector('{MAP} iframe')") is None
    look.shot("fallback-list")
    # A step of the list leads to its run, and the map is closed.
    look.page.click(f"{MAP} [data-machine=lab] [data-part=machine-map-step]")
    look.page.js(f"await until(() => location.hash === '#entryrun/run-1' && !document.querySelector('{MAP}'), 5000); return 1")
    assert not look.page.errors, look.page.errors


# As it opens, what the machines have is asked for again, once; the map stands meanwhile and shows it when it is there.
def test_new_hardware_comes_onto_the_open_map(world, look):
    world.machines = [_machine("lab", "lab-box")]
    look.open()
    assert "64 GB" in look.frame(WORDS) and "RTX 5090" not in look.frame(WORDS)
    world.machines[0]["facts"]["gpu"] = {"present": True, "name": "RTX 5090", "memory_mb": 32 * GB}
    look.frame("await until(() => document.querySelector('svg.canvas').textContent.includes('RTX 5090'), 15000); return 1")
    assert world.fresh == [[]], "asked for once, not each time the map is read"
    assert not look.page.errors, look.page.errors


FOUND = """Host nas
  HostName 192.168.1.20
  User root
  Port 2222
Host tower
  HostName tower.home
Host git-box
  HostName github.com
Host behind
  ProxyJump nas
Host *
  User ada
"""
# The fields of the form that adds a machine, without Incus or with it.
FIELDS = """await until(() => document.getElementById('%s-host')); const v = k => document.getElementById('%s-' + k).value;
    return [v('label'), v('user'), v('host'), v('port')]"""


# The computers of the person's SSH settings are one folded line in Settings and a link beside the map's title; Add
# opens the form filled in, and adds nothing.
def test_computers_of_the_ssh_settings_are_offered(world, look, tmp_path, monkeypatch):
    page, config = look.page, tmp_path / "made-up" / "config"
    monkeypatch.setattr(ssh_config, "file", lambda: config)
    look.open()
    page.js("await new Promise(r => setTimeout(r, 500)); return 1")
    assert page.js(f"return [!document.getElementById('machines-found-body'), document.querySelector('{MAP} .mmap-found').offsetHeight]") == [True, 0], "none, so nothing is shown"
    page.press("Escape")
    config.parent.mkdir()
    config.write_text(FOUND, encoding="utf-8")
    page.js("location.hash = '#settings/models'; await until(() => !document.getElementById('machine-add')); return 1")
    page.js("location.hash = '#settings/machines'; await until(() => document.getElementById('machines-found-body'), 20000); return 1", timeout=40)
    fold = "[aria-controls=machines-found-body]"
    assert page.js(f"return [document.querySelector('{fold}').innerText, document.getElementById('machines-found-body').hidden]") == ["From your SSH settings (2)", True]
    look.shot("settings-closed")
    page.click(fold)
    rows = "return [...document.querySelectorAll('[data-part=machine-found] li')].map(li => li.innerText.replace(/\\n+/g, ' | '))"
    assert page.js(rows) == ["nas | root@192.168.1.20:2222 | Add", "tower | ada@tower.home | Add"]
    # Filled in, whichever way its steps are kept apart.
    page.click("[data-part=machine-found] li button")
    assert page.js(FIELDS % ("machine", "machine")) == ["nas", "root", "192.168.1.20", "2222"]
    page.js("document.getElementById('machine-iso-bare').click(); return 1")
    assert page.js(FIELDS % ("machine-bare", "machine-bare")) == ["nas", "root", "192.168.1.20", "2222"]
    look.shot("add-filled-in")
    page.press("Escape")
    page.js("document.getElementById('machine-add').click(); return 1")
    assert page.js(FIELDS % ("machine", "machine")) == ["", "", "", "22"], "the plain way in stays empty"
    page.press("Escape")
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
        for w, h in ((1280, 1000), (390, 844)):
            page.size(w, h)
            page.js("document.getElementById('machines-found-body').scrollIntoView({block: 'center'}); return 1")
            assert page.js("return document.documentElement.scrollWidth - innerWidth") <= 1
            look.shot(f"settings-{theme}-{w}")
    page.size(1280, 1000)
    # From the map, over it: the window keeps its size, and adding from there reads the map again.
    world.machines = [_machine("lab", "lab-box")]
    for theme in ("dark", "light"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
        page.click("#machine-map-open")
        look.drawn()
        page.js(f"await until(() => document.querySelector('{MAP} .mmap-found').offsetHeight); return 1")
        look.shot(f"map-{theme}")
        page.click(f"{MAP} .mmap-found")
        assert page.js(rows + ".slice(-2)") == ["nas | root@192.168.1.20:2222 | Add", "tower | ada@tower.home | Add"]
        look.shot(f"map-offers-{theme}")
        page.press("Escape")
        page.press("Escape")
        page.js(f"await until(() => !document.querySelector('{MAP}')); return 1")
    page.click("#machine-map-open")
    look.drawn()
    page.js(f"await until(() => document.querySelector('{MAP} .mmap-found').offsetHeight); return 1")
    page.click(f"{MAP} .mmap-found")
    page.click("[data-part=machine-map-offers] li:last-child button")
    assert page.js(FIELDS % ("machine", "machine")) == ["tower", "ada", "tower.home", "22"]
    assert page.js("return document.querySelector('[data-part=machine-map-offers]')") is None
    # (Its answer stands in for the setup, which reaches the machine.)
    page.js("window.machinePost = async (id, act, body) => { window.posted = [id, act, body]; return {ok: true}; }; return 1")
    world.machines.append(_machine("tower", "tower", ssh={"user": "ada", "host": "tower.home", "port": 22}))
    page.click("#machine-existing-go")
    page.js(f"await until(() => document.querySelector('{MAP} .mmap-found').textContent.endsWith('(1)')); return 1")
    assert page.js("return posted") == ["", "add-existing", {"label": "tower", "host": "tower.home", "port": 22, "user": "ada"}]
    look.frame("await until(() => document.querySelector('svg.canvas').textContent.includes('tower.home')); return 1")
    # On a phone it is a line of its own over the list.
    page.size(390, 844)
    page.js(f"await until(() => !document.querySelector('{MAP} iframe')); return 1")
    assert page.js("return document.documentElement.scrollWidth - innerWidth") <= 1
    for theme in ("light", "dark"):
        page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
        look.shot(f"map-{theme}-390")
    assert not page.errors, page.errors
