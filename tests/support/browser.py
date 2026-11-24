# tests/support/browser.py
# Purpose: Drives the real page in headless Chrome over the DevTools protocol.
# Used by: tests/support/signin.py, tests/support/journeys.py, tests/support/loop_journeys.py,
#   tests/access/test_owner_auth_browser.py, tests/ui/test_phone_layout.py and 169 other test
#   modules.
# Shared by the tests that interact with the UI rather than only read its DOM: these click, type
# and wait. websockets is a declared dev dependency; a missing one is a broken environment, not a
# skip. Importing this module raises RuntimeError when HASKAP_BROWSER_TESTS=required and no Chrome
# or Chromium is on PATH.

from __future__ import annotations

import base64
import contextlib
import json
import os
import shutil
import subprocess
import time
import urllib.request
from pathlib import Path

from websockets.sync import client as ws_client

from tests.support import testroot

# The browser the page tests drive over the DevTools protocol: Chrome or
# Chromium, whichever this computer has (a documented prerequisite;
# ./setup.sh installs everything else).
CHROME = next((c for c in ("google-chrome", "chromium", "chromium-browser")
               if shutil.which(c)), None)
# `make test-browser` and the release check set this: there, a machine without
# Chrome is a failed job, not a green one that ran no browser test. Elsewhere
# the browser tests skip, saying why.
BROWSER_REQUIRED = os.environ.get("HASKAP_BROWSER_TESTS") == "required"
if CHROME is None and BROWSER_REQUIRED:
    raise RuntimeError("HASKAP_BROWSER_TESTS=required, but no google-chrome, chromium or "
                       "chromium-browser is on PATH")

# A condition that throws (the page is between documents, an element not
# drawn yet) is not yet true: it is asked again, and its last error is shown
# if the wait times out.
# First, the page whole: its scripts are parts of it (page/*.js), so a script run while it is still
# loading would call what is not there yet.
_UNTIL = ("if (document.readyState === 'loading') await new Promise(r =>"
          " document.addEventListener('DOMContentLoaded', r, {once: true}));"
          " const until = async (f, ms = 15000) => { const t = Date.now(); let err = '';"
          " while (Date.now() - t < ms) { let v; try { v = await f(); } catch (e) { err = String(e); }"
          " if (v) return v;"
          " await new Promise(r => setTimeout(r, 50)); }"
          " const shown = (document.querySelector('[role=dialog]') || document.getElementById('thread')"
          " || document.body).innerText.slice(0, 1500);"
          " throw new Error('timed out: ' + f + (err ? '\\n--- last error: ' + err : '') + '\\n--- on screen:\\n' + shown); };")

# What DevTools answers to a Runtime.evaluate whose document was replaced while it ran, or
# before the new document's context is there (Page.js runs it again).
_REPLACED = ("Inspected target navigated or closed", "Execution context was destroyed",
             "Cannot find default execution context", "Cannot find context with specified id")


# Page.click's aim: waits until the element `sel` names can take a click, at most `ms`, looking it up
# again each frame (one the page has drawn again is measured where it now is). Ready: on the page,
# visible, enabled, its middle in the viewport (scrolled there), the same box for two frames (a
# background tab draws no frames: a timer stands in), and the element (or one inside it) at its
# middle (while another is there, it is scrolled to the centre, end, start or nearest edge in turn).
# Then a capture listener for the press is armed: a press that reaches another element (the page
# moved after aiming) is stopped before the page sees it, and so is the click that would follow; a
# release elsewhere is too, unless the page took the pointer on the press (pointer capture).
# Returns: {at: [x, y]} once ready, else {why} with the condition that failed last.
_AIM = r"""
const named = n => !n ? 'nothing' : n.nodeType !== 1 ? 'text' : n.tagName.toLowerCase() + (n.id ? '#' + n.id : '')
  + (typeof n.className === 'string' && n.className.trim() ? '.' + n.className.trim().split(/\s+/).join('.') : '');
// Disabled as the browser has it: such a control is sent no click at all. (One marked aria-disabled
// is pressed: the page decides what that press does.)
const disabled = e => ['BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'OPTION', 'OPTGROUP'].includes(e.tagName)
  && (e.disabled || !!e.closest('fieldset[disabled]'));
const frame = () => new Promise(r => { requestAnimationFrame(() => r()); setTimeout(r, 100); });
const arm = e => {
  if (window.__haskapClick) window.__haskapClick.off();
  const g = {e, seen: [], why: '', down: '', captured: false};
  const kinds = ['pointerdown', 'mousedown', 'gotpointercapture', 'pointerup', 'mouseup', 'click'];
  const on = ev => {
    if (g.done) return;
    // The page took the pointer on the press (a drag surface): the release and click go where it says.
    if (ev.type === 'gotpointercapture') { g.captured = g.down === 'in'; return; }
    const inside = ev.target instanceof Node && (ev.target === e || e.contains(ev.target));
    if (!g.down && (ev.type === 'pointerdown' || ev.type === 'mousedown')) {
      g.down = inside ? 'in' : 'out';
      if (!inside) g.why = 'the page moved: the press reached ' + named(ev.target);
    }
    // A click the release made elsewhere (the page moved between press and release).
    if (g.down === 'in' && ev.type === 'click' && !inside && !g.captured && e.isConnected) {
      g.down = 'out'; g.why = 'the page moved: the release reached ' + named(ev.target);
    }
    if (g.down === 'out') { ev.preventDefault(); ev.stopImmediatePropagation(); return; }
    if (inside) g.seen.push(ev.type);
    // After its click the page's own follow-ups pass (a label's click on its input).
    if (ev.type === 'click') g.done = true;
  };
  for (const k of kinds) addEventListener(k, on, true);
  g.off = () => { for (const k of kinds) removeEventListener(k, on, true); };
  window.__haskapClick = g;
};
// Where the element is scrolled to, in turn, while something else covers its middle (a sticky bar,
// the edge of a scrolling box).
const ALIGN = ['center', 'end', 'start', 'nearest'];
const aim = async (sel, ms) => {
  const end = Date.now() + ms;
  let e = null, last = null, why = '', tries = 0, covered = '';
  for (;;) {
    const now = document.querySelector(sel);
    if (now !== e) { e = now; last = null; tries = 0; covered = ''; }
    const r = e && e.getBoundingClientRect(), cs = e && getComputedStyle(e);
    const x = r && r.left + r.width / 2, y = r && r.top + r.height / 2;
    if (!e) why = 'it is not on the page';
    else if (!r.width || !r.height || cs.visibility !== 'visible') why = 'it is not visible';
    else if (disabled(e)) why = 'it is disabled';
    else if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) {
      e.scrollIntoView({block: 'center', inline: 'center'}); last = null; why = 'it is out of view';
    } else if (!last || last.some((v, i) => v !== [r.left, r.top, r.width, r.height][i])) {
      last = [r.left, r.top, r.width, r.height]; why = 'it is still moving';
    } else {
      const hit = document.elementFromPoint(x, y);
      if (hit === e || e.contains(hit)) { arm(e); return {at: [x, y]}; }
      why = covered = named(hit) + ' would receive the click';
      e.scrollIntoView({block: ALIGN[tries++ % ALIGN.length], inline: 'center'}); last = null;
    }
    // A timeout still names what is covering the point, even if no second frame arrived.
    if (Date.now() >= end) {
      const hit = why === 'it is still moving' && e && document.elementFromPoint(x, y);
      if (hit && hit !== e && !e.contains(hit)) covered = named(hit) + ' would receive the click';
      return {why: why === 'it is still moving' && covered ? covered : why};
    }
    await frame();
  }
};
"""
# Page.click's confirmation, after the press and release: the armed listener's verdict, removed.
# Returns: '' when the element received the press and its click (or left the page on its own press);
#   else why not.
_DELIVERED = r"""
const g = window.__haskapClick; window.__haskapClick = null;
// Gone with the document: the click opened another page.
if (!g) return '';
g.off();
if (g.why) return g.why;
if (!g.seen.includes('pointerdown') && !g.seen.includes('mousedown')) return 'the press did not reach it';
if (!g.captured && !g.seen.includes('click') && g.e.isConnected) return 'its click did not arrive';
return '';
"""


# One headless Chrome tab, its browser in a process group of its own tracked by testroot (so the
# test's end stops it). `js` runs an async function body in the page (with `until(f, ms)`
# available) and returns its value; `errors` collects the page's uncaught exceptions.
class Page:
    # Starts Chrome on `profile`, connects to its page over the DevTools websocket and sets the size.
    # Errors: AssertionError when Chrome opens no debugging port; RuntimeError when it shows no page
    #   within 10 s.
    def __init__(self, profile: Path, width: int = 1280, height: int = 900,
                 extra_args: tuple[str, ...] = ()):
        # Its own session, so its renderers and helpers are one group that a
        # stop reaches whole, and tracked, so the test's end stops it
        # whatever the test did (tests/support/testroot.py, tests/support/rootplugin.py).
        self.proc = subprocess.Popen(
            [CHROME, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
             f"--user-data-dir={profile}", "--remote-debugging-port=0", *extra_args,
             "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, start_new_session=True)
        testroot.track(self.proc, "chrome", group=True)
        port = None
        for line in self.proc.stderr:
            if "DevTools listening on ws://" in line:
                port = int(line.split("ws://127.0.0.1:")[1].split("/")[0])
                break
        assert port, "Chrome did not open its debugging port"
        self.port = port
        target, deadline = None, time.monotonic() + 10
        while target is None:
            tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=10))
            target = next((t for t in tabs if t["type"] == "page"), None)
            if target is None:
                if time.monotonic() > deadline:
                    raise RuntimeError(f"Chrome showed no page to drive within 10 s: {tabs}")
                time.sleep(0.1)
        self.ws = ws_client.connect(target["webSocketDebuggerUrl"], max_size=None)
        self._n = 0
        self.errors: list[str] = []
        self.call("Runtime.enable")
        self.size(width, height)

    # Sends one DevTools command and waits for its answer, noting page exceptions on the way.
    # Returns: the answer message.
    def call(self, method: str, timeout: float = 120, **params):
        self._n += 1
        n = self._n
        self.ws.send(json.dumps({"id": n, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv(timeout=timeout))
            if msg.get("method") == "Runtime.exceptionThrown":
                d = msg["params"]["exceptionDetails"]
                self.errors.append((d.get("exception") or {}).get("description") or d.get("text", ""))
            if msg.get("id") == n:
                return msg

    # Navigates the tab to `url` (without waiting for the load).
    def goto(self, url: str) -> None:
        self.call("Page.navigate", url=url)

    # Runs `body` as an async function in the page and returns its value. When the document it
    # runs in is replaced before it finishes (a reload or navigation lands while it waits), it is
    # run again in the document that replaced it: a wait started just before a navigation then
    # waits in the new page, instead of ending with no value as though it had passed.
    # Errors: AssertionError when the script throws (its exception details in the message), or
    #   when DevTools refuses it (the tab closed, or no new document within `timeout`).
    def js(self, body: str, timeout: float = 120):
        deadline = time.monotonic() + timeout
        while True:
            r = self.call("Runtime.evaluate", timeout=timeout, awaitPromise=True,
                          returnByValue=True, expression="(async () => { " + _UNTIL + body + " })()")
            refused = (r.get("error") or {}).get("message", "")
            if not refused:
                break
            assert any(m in refused for m in _REPLACED) and time.monotonic() < deadline, (
                f"the page could not run the script: {refused}")
            time.sleep(0.05)
        res = r.get("result") or {}
        assert "exceptionDetails" not in res, json.dumps(res.get("exceptionDetails"))[:800]
        return (res.get("result") or {}).get("value")

    # Reloads the page and waits until the document that replaces it has loaded (every inline
    # page script run). A script sent right after location.reload() can still run in the old
    # document, or in the new one while it is still being read; the old one is marked, and the
    # wait is for a complete document without the mark.
    def reload(self, timeout: float = 60) -> None:
        self.js("window.__haskapOldDocument = true; location.reload(); return 1")
        self.js("await until(() => !window.__haskapOldDocument && document.readyState === 'complete',"
                f" {int(timeout * 1000)}); return 1", timeout=timeout + 30)

    # Sets the viewport (a width under 500 is emulated as mobile).
    def size(self, width: int, height: int) -> None:
        self.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
                  deviceScaleFactor=1, mobile=width < 500)

    # Writes a screenshot of the whole page: the viewport grown to the thread's height (at most 6000 px),
    # drawn with its fonts, then set back to `width` x 900.
    def screenshot(self, path: Path, width: int = 1280) -> None:
        self.size(width, 900)
        h = self.js("return Math.max(900, document.getElementById('thread').scrollHeight + 260)")
        self.size(width, min(int(h), 6000))
        # Drawn at the new size, with its fonts: two frames after the resize.
        self.js("await document.fonts.ready;"
                " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));"
                " return 1", timeout=30)
        Path(path).write_bytes(base64.b64decode(self.call("Page.captureScreenshot")["result"]["data"]))
        self.size(width, 900)

    # Writes a screenshot of the viewport as it is, at its current size.
    def shot(self, path: Path) -> None:
        Path(path).write_bytes(base64.b64decode(self.call("Page.captureScreenshot")["result"]["data"]))

    # A real mouse click (press and release) at the middle of the element `selector` names, as a
    # person's click is made, focus included, not a script calling .click(). It is made once the
    # element is on the page, visible, enabled, in view and in the same place for two animation
    # frames, and once the element is what the middle point shows (nothing covers it). A capture
    # listener then confirms that the press reached the element; a press the page moved onto
    # another element is not delivered there, and the click is aimed again, until `timeout`.
    # Errors: AssertionError naming the condition that last failed (not on the page, not visible,
    #   disabled, still moving, the element in the way, the press reaching another element).
    def click(self, selector: str, timeout: float = 15) -> None:
        sel = json.dumps(selector)
        deadline = time.monotonic() + timeout
        while True:
            left = max(0.0, deadline - time.monotonic())
            aim = self.js(_AIM + f"return await aim({sel}, {int(left * 1000)})", timeout=left + 60)
            why = aim.get("why", "")
            if not why:
                x, y = aim["at"]
                for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
                    self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left",
                              clickCount=0 if kind == "mouseMoved" else 1)
                why = self.js(_DELIVERED) or ""
                if not why:
                    return
            if time.monotonic() >= deadline:
                raise AssertionError(f"{selector} could not be clicked within {timeout} s: {why}")

    # Types text into whatever has focus, as the keyboard enters it.
    def type(self, text: str) -> None:
        self.call("Input.insertText", text=text)

    # A real key press (Enter, Tab, Escape, an arrow key, Home or End) on whatever has focus, as
    # the browser delivers one.
    # Errors: KeyError for another key.
    def press(self, key: str = "Enter") -> None:
        codes = {"Enter": (13, "\r"), "Tab": (9, ""), "Escape": (27, ""), "ArrowDown": (40, ""),
                 "ArrowUp": (38, ""), "ArrowLeft": (37, ""), "ArrowRight": (39, ""),
                 "Home": (36, ""), "End": (35, "")}
        vk, text = codes[key]
        self.call("Input.dispatchKeyEvent", type="keyDown", key=key, code=key,
                  windowsVirtualKeyCode=vk, **({"text": text} if text else {}))
        self.call("Input.dispatchKeyEvent", type="keyUp", key=key, code=key, windowsVirtualKeyCode=vk)

    # Closes the websocket and stops the browser's process group.
    def close(self) -> None:
        try:
            self.ws.close()
        finally:
            testroot.stop_process(self.proc, 2.0, group=True)

    # Closes the browser the way a person does, so it writes its profile (local storage included)
    # before it exits; then closes as close() does.
    def quit(self) -> None:
        with contextlib.suppress(Exception):   # the hard stop below is the fallback
            info = json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version",
                                                    timeout=10))
            browser = ws_client.connect(info["webSocketDebuggerUrl"], max_size=None)
            browser.send(json.dumps({"id": 1, "method": "Browser.close"}))
            self.proc.wait(timeout=20)
        self.close()
