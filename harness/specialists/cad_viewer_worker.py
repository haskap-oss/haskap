# harness/specialists/cad_viewer_worker.py
# Purpose: The confined headless model viewer of a CAD review: drives three-cad-viewer in Chrome and answers JSON requests.
# Used by: run as a confined subprocess by harness.specialists.cad_viewer (VIEWER_WORKER, argv
#   [sys.executable, -I, cad_viewer_worker.py, <config>]).
#
# Started through harness.runtime.confine with no network and its own scratch folder as the only
# writable place. It drives the installed Chrome through Playwright, as the browser worker does,
# with WebGL drawn by SwiftShader (no GPU). The page is the run page's own model viewer
# (harness/ui/cad_frame/viewer.js) and its three-cad-viewer files, served from fixed files by a
# Playwright route; every other request is refused. The model it shows is the viewer data the
# kernel made from the candidate's export. One JSON request per stdin line, one JSON line on
# stdout; a picture is written as a PNG into the scratch folder and named in the answer.

from __future__ import annotations

import base64
import contextlib
import json
import os
import sys
import time
from pathlib import Path

FRAME = Path(__file__).resolve().parents[1] / "ui" / "cad_frame"
ORIGIN = "http://cad-view.invalid"
# The three-cad-viewer files the page loads: these and nothing else.
TCV_FILES = ("three-cad-viewer.esm.min.js", "three-cad-viewer.css")
_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="/tcv/three-cad-viewer.css"><style>html,body{margin:0;background:#fff}</style>
</head><body><div id="cad"></div><script type="module">
import { start } from "/viewer.js";
try {
  const shapes = await (await fetch("/model.json")).json();
  window.hk = start(document.getElementById("cad"), shapes, W, H);
  window.hkReady = "ok";
} catch (e) { window.hkReady = "error: " + e; }
</script></body></html>"""
# Chrome's flags: WebGL by SwiftShader, which needs no GPU; no first-run work; Chrome's own
# sandbox off, since the process tree is already confined (Landlock and seccomp) and its
# namespaces may not be available inside a run's sandbox.
CHROME_ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-first-run",
               "--no-sandbox", "--disable-extensions", "--disable-background-networking"]


# Writes obj to stdout as one JSON line and flushes it.
def _say(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


# One viewer page: Chrome, the page and its configuration.
class Viewer:
    # Inputs: cfg {"model": viewer data path, "tcv": three-cad-viewer dist folder, "out": scratch
    #   folder for pictures, "size": [w, h], and on a Mac "chrome": the verified executable}.
    def __init__(self, cfg: dict):
        self.model, self.tcv = Path(cfg["model"]), Path(cfg["tcv"])
        self.out = Path(cfg["out"])
        self.size = [int(v) for v in cfg.get("size") or (960, 720)]
        self.chrome = str(cfg.get("chrome") or "")
        self.refused: list[str] = []
        self.errors: list[str] = []
        self.n = 0

    # Serves the page's fixed files; refuses every other request.
    def _route(self, route) -> None:
        url = route.request.url
        path = url[len(ORIGIN):] if url.startswith(ORIGIN) else ""
        files = {"/viewer.js": (FRAME / "viewer.js", "text/javascript"),
                 "/model.json": (self.model, "application/json"),
                 **{f"/tcv/{n}": (self.tcv / n, "text/css" if n.endswith(".css")
                                  else "text/javascript") for n in TCV_FILES}}
        if path in ("/", "/index.html"):
            page = _PAGE.replace("W, H", f"{self.size[0]}, {self.size[1]}")
            return route.fulfill(status=200, body=page, headers={"content-type": "text/html"})
        if path in files and files[path][0].is_file():
            p, ct = files[path]
            return route.fulfill(status=200, body=p.read_bytes(), headers={"content-type": ct})
        self.refused.append(url[:200])
        return route.abort("blockedbyclient")

    # Starts Chrome and loads the model.
    # Returns: "" when the model is shown, else why not.
    def start(self) -> str:
        from playwright.sync_api import sync_playwright

        self.pw = sync_playwright().start()
        # cfg["chrome"] (macOS only, cad_viewer._mac_chrome) is the signature-verified Chrome;
        # elsewhere Playwright's "chrome" channel finds the installed Google Chrome.
        where = ({"executable_path": self.chrome} if self.chrome else {"channel": "chrome"})
        if self.chrome and os.environ.get("TMPDIR"):
            # The Mac's Chrome tool policy (macos_seatbelt.chrome_rules) lets Chrome bind its
            # ProcessSingleton socket only in this worker's own folder: Chrome takes its
            # temporary folder from MAC_CHROMIUM_TMPDIR, not TMPDIR.
            os.environ["MAC_CHROMIUM_TMPDIR"] = os.environ["TMPDIR"]
        self.browser = self.pw.chromium.launch(**where, headless=True, args=CHROME_ARGS,
                                               timeout=60_000)
        w, h = self.size
        self.ctx = self.browser.new_context(viewport={"width": w, "height": h},
                                            device_scale_factor=1, service_workers="block",
                                            accept_downloads=False)
        self.ctx.route("**/*", self._route)
        self.page = self.ctx.new_page()
        self.page.on("pageerror", lambda e: self.errors.append(str(e)[:500]))
        self.page.goto(ORIGIN + "/index.html")
        self.page.wait_for_function("window.hkReady", timeout=60_000)
        ready = self.page.evaluate("window.hkReady")
        return "" if ready == "ok" else str(ready)[:500]

    # Waits until the view has been drawn again.
    def _drawn(self) -> None:
        self.page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")

    # Writes the current picture to the scratch folder.
    # Returns: its path.
    def picture(self) -> str:
        self._drawn()
        url = self.page.evaluate("window.hk.image()")
        self.n += 1
        path = self.out / f"view-{self.n:03d}.png"
        path.write_bytes(base64.b64decode(url.split(",", 1)[1]))
        return str(path)

    # Answers one request: op "call" runs window.hk[fn](...args) (fn one of CALLS), then gives
    # the viewer's state and, when picture is true, a new picture.
    def do(self, req: dict) -> dict:
        op = req.get("op")
        if op == "call":
            fn = str(req.get("fn") or "")
            if fn not in CALLS:
                return {"ok": False, "error": f"no viewer call {fn!r}"}
            try:
                result = self.page.evaluate("([fn, args]) => window.hk[fn](...args)",
                                            [fn, list(req.get("args") or [])])
            except Exception as exc:  # noqa: BLE001 - the page's own error, said back
                msg = str(exc).split("Error: ", 1)[-1].splitlines()[0]
                return {"ok": False, "error": msg[:400]}
            out = {"ok": True, "result": result,
                   "state": self.page.evaluate("window.hk.state()")}
            if req.get("picture"):
                out["picture"] = self.picture()
            return out
        if op == "picture":
            return {"ok": True, "picture": self.picture(),
                    "state": self.page.evaluate("window.hk.state()")}
        return {"ok": False, "error": f"no such request {op!r}"}

    # Closes Chrome and Playwright.
    def close(self) -> dict:
        for f in (lambda: self.browser.close(), lambda: self.pw.stop()):
            # Closing what may already be gone.
            with contextlib.suppress(Exception):
                f()
        return {"ok": True, "op": "close", "refused": self.refused, "page_errors": self.errors}


# The page functions a request may call (window.hk in viewer.js).
CALLS = ("parts", "view", "orbit", "zoom", "pan", "target", "frame", "show", "section", "ray",
         "state", "resize")


# The worker's entry point: sys.argv[1] is the configuration (Viewer). Says {"ready": true,
# "parts": [...], "state": {...}} or {"ready": false, "error"}, then answers each stdin line
# until {"op": "close"} or the end of stdin.
def main() -> int:
    cfg = json.loads(sys.argv[1])
    v = Viewer(cfg)
    started = time.time()
    try:
        why = v.start()
    except Exception as exc:  # noqa: BLE001 - a viewer that cannot start says why
        # The whole of it (Chrome's own log is in Playwright's message) goes to the error output.
        sys.stderr.write(f"{type(exc).__name__}: {exc}\n")
        why = f"{type(exc).__name__}: {str(exc).splitlines()[0][:300]}"
    if why:
        _say({"ready": False, "error": why, "page_errors": v.errors})
        v.close()
        return 3
    _say({"ready": True, "seconds": round(time.time() - started, 2),
          "parts": v.page.evaluate("window.hk.parts()"),
          "state": v.page.evaluate("window.hk.state()")})
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
        except ValueError:
            _say({"ok": False, "error": "not JSON"})
            continue
        if req.get("op") == "close":
            _say(v.close())
            return 0
        try:
            _say(v.do(req))
        except Exception as exc:  # noqa: BLE001 - every request gets an answer
            _say({"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"})
    _say(v.close())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
