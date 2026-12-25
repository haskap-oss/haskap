# adapters/homelab_diagram_adapter/shim/serve.py
# Purpose: The MCP server command Homelab Diagram gives its host agent, run inside the host's
#   jail. It starts the pinned Homelab Diagram server unmodified on this jail's loopback, opens
#   its editor in the pinned headless Chrome, and relays MCP over stdio to it through its own
#   bridge (HomelabDiagram.Server --mcp-stdio), so every tool of the project's own (get_overview,
#   add_device, connect, render and the rest) is passed through as it is. The editor keeps files
#   for a person at its buttons, so this adds five tools that press them: open_file, save_file,
#   export_image, export_list and import_device_list. The editor asks once whether an assistant
#   may use the diagram in its tab; that tab is the run's own, opened empty for the agent the
#   person started, so it is answered with its Allow button. The editor draws in one dark theme:
#   a picture is exported by it as SVG and given the colours of the person's Haskap theme
#   (HASKAP_THEME, shim/theme.py), and its own code makes the PNG from that.
# Used by: adapters/homelab_diagram_adapter/manifest.yaml (pack.mcp.homelab-diagram), started by
#   the host agent from its MCP settings; tests/entries/test_homelab_diagram_pack.py. Run with
#   the pack's own environment's Python and -I (websockets, for Chrome's DevTools Protocol).
#
#   serve.py SERVER CHROME
#
# The server's and Chrome's output goes to homelab-diagram.log in $TMPDIR (the run's scratch):
# stdout is the MCP protocol and carries nothing else.

from __future__ import annotations

import atexit
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

# (-I leaves this file's folder off the path.)
sys.path.insert(0, str(Path(__file__).resolve().parent))

import theme

START_TIMEOUT = 90.0
WAIT = 30.0
# Run in the page before the editor's own code: Chrome's save dialog is taken away, so the
# editor downloads its files instead (as it does in a browser without that dialog), its
# question about an assistant is answered with Allow, and a file it has read is noted once the
# editor (one thread with this page) has had its turn to load it.
PAGE = """
delete window.showSaveFilePicker;
const text = File.prototype.text;
File.prototype.text = async function () {
  const all = await text.call(this);
  requestAnimationFrame(() => setTimeout(() => { window.haskapRead = true; }, 100));
  return all;
};
new MutationObserver(() => {
  const d = document.querySelector('[role=alertdialog]');
  if (d && d.querySelector('#confirm-title')?.textContent === 'Allow an AI assistant?')
    d.querySelector('.btn.primary').click();
}).observe(document, {childList: true, subtree: true});
"""


# Which of these logos (data: addresses) are drawn all in white or all in black, on nothing: they
# cannot be seen on a page of the same shade. One that fills its square, or has both, can.
SHADES = """
async (logos) => Promise.all(logos.map(async src => {
  const img = new Image(); img.src = src;
  try { await img.decode(); } catch { return ''; }
  const c = document.createElement('canvas'); c.width = c.height = 64;
  const g = c.getContext('2d'); g.drawImage(img, 0, 0, 64, 64);
  const d = g.getImageData(0, 0, 64, 64).data;
  let drawn = 0, light = 0, dark = 0;
  for (let i = 0; i < d.length; i += 4) {
    if (d[i + 3] < 128) continue;
    const y = (0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2]) / 255;
    drawn++; if (y > 0.72) light++; else if (y < 0.16) dark++;
  }
  if (!drawn || drawn > 0.9 * 64 * 64) return '';
  return light > 0.6 * drawn && !dark ? 'light' : dark > 0.6 * drawn && !light ? 'dark' : '';
}))
"""
# Makes the PNG of a drawing with the editor's own code, which then downloads it.
PNG = """
async (svg, scale) => {
  const [, w, h] = svg.match(/<svg [^>]*?viewBox="0 0 ([0-9.]+) ([0-9.]+)"/);
  await (await import('/js/editor.js')).savePng(svg, +w, +h, scale, 'network.png');
}
"""


# Returns: The JSON schema of a tool's arguments: ``props``, with ``required`` ones named.
def _schema(required: list[str], **props: dict) -> dict:
    return {"type": "object", "properties": props, "required": required,
            "additionalProperties": False}


_PATH = {"type": "string", "description": "The file, absolute or in the working folder."}
_REDACTED = {"type": "boolean", "default": True,
             "description": "Replace the domain, Wi-Fi names and public IP addresses, and leave "
                            "out private details, as the editor's own switch does."}
TOOLS = [
    {"name": "open_file", "title": "Open a project file",
     "description": "Opens a .homelab.json project (or an old inventory.yaml) in the editor, in "
                    "place of the diagram there. Refused while that one has unsaved changes, "
                    "unless discard is true.",
     "inputSchema": _schema(["path"], path=_PATH, discard={"type": "boolean", "default": False})},
    {"name": "save_file", "title": "Save the project file",
     "description": "Saves the diagram as a .homelab.json project file, with everything in it "
                    "(nothing redacted). The person can open it in the editor.",
     "inputSchema": _schema(["path"], path=_PATH)},
    {"name": "export_image", "title": "Export an image",
     "description": "Exports the whole diagram as a PNG or SVG file, by the path's ending, in "
                    "the colours of the person's Haskap theme (light or dark). Colours the "
                    "person chose in the editor stay.",
     "inputSchema": _schema(["path"], path=_PATH, redacted=_REDACTED,
                            colours={"type": "string", "enum": ["haskap", "editor"],
                                     "default": "haskap",
                                     "description": "editor: the editor's own dark colours, as "
                                                    "render shows them."},
                            scale={"type": "number", "enum": [1, 1.6, 2], "default": 1.6,
                                   "description": "A PNG's resolution."})},
    {"name": "export_list", "title": "Export the device list",
     "description": "Exports the inventory (every device and item with its address, network and "
                    "place) as a .csv or .md file, by the path's ending.",
     "inputSchema": _schema(["path"], path=_PATH, redacted=_REDACTED)},
    {"name": "import_device_list", "title": "Import a device list",
     "description": "Adds or updates devices from a CSV or JSON list, as one undo step. Answers "
                    "with what it changed.",
     "inputSchema": _schema(["path"], path=_PATH)},
]


# What a tool answers when it could not do what was asked; its text is for the agent.
class ToolError(Exception):
    pass


# Returns: A free port on loopback.
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Stops ``proc``, then kills it if it lingers.
def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


# The editor's tab in headless Chrome, worked through its DevTools connection.
class Tab:
    # Starts Chrome on ``url`` with its profile and downloads in ``folder``, and waits until
    # the editor is up. Errors: RuntimeError or TimeoutError when it does not come up.
    def __init__(self, chrome: str, url: str, folder: Path, log) -> None:
        self.downloads = folder / "downloads"
        self.downloads.mkdir(parents=True)
        self._n = 0
        self._lock = threading.Lock()
        self._changed = threading.Condition()
        self._answers: dict[int, dict] = {}
        self._events: list[dict] = []
        self._closed = False
        proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        # (Haskap's jail is the sandbox: Chrome's own cannot start inside it.)
        self.proc = subprocess.Popen(
            [chrome, "--headless", "--no-sandbox", "--disable-gpu", "--no-first-run",
             "--no-default-browser-check", "--disable-dev-shm-usage", "--lang=en-US",
             "--window-size=1600,1000", "--remote-debugging-port=0",
             f"--user-data-dir={folder / 'profile'}",
             *([f"--proxy-server={proxy}"] if proxy else []), "about:blank"],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        atexit.register(_stop, self.proc)
        port_file = folder / "profile" / "DevToolsActivePort"
        lines = self._until(lambda: self._read_port(port_file), START_TIMEOUT, "Chrome")
        self._ws = connect(f"ws://127.0.0.1:{lines[0]}{lines[1]}", max_size=None,
                           compression=None, proxy=None)
        threading.Thread(target=self._read, daemon=True).start()
        self._session = ""
        target = next(t["targetId"] for t in self.call("Target.getTargets")["targetInfos"]
                      if t["type"] == "page")
        self.call("Browser.setDownloadBehavior", behavior="allowAndName",
                  downloadPath=str(self.downloads), eventsEnabled=True)
        self._session = self.call("Target.attachToTarget", targetId=target,
                                  flatten=True)["sessionId"]
        for method, params in (("Page.enable", {}), ("DOM.enable", {}),
                               ("Page.setInterceptFileChooserDialog", {"enabled": True}),
                               ("Page.addScriptToEvaluateOnNewDocument", {"source": PAGE}),
                               ("Page.navigate", {"url": url})):
            self.call(method, **params)
        self.until("!!document.querySelector('.toolbar')", START_TIMEOUT, "the editor")

    # Returns: The two lines of Chrome's port file (port, path), None until it is written.
    def _read_port(self, path: Path) -> list[str] | None:
        if self.proc.poll() is not None:
            raise RuntimeError("Chrome ended as it started")
        try:
            lines = path.read_text(encoding="utf-8").split()
        except OSError:
            return None
        return lines if len(lines) == 2 else None

    # Keeps what Chrome sends: answers by their number, events in order.
    def _read(self) -> None:
        try:
            for raw in self._ws:
                m = json.loads(raw)
                with self._changed:
                    if "id" in m:
                        self._answers[m["id"]] = m
                    elif m["method"] in ("Page.fileChooserOpened", "Browser.downloadProgress"):
                        self._events.append(m)
                    self._changed.notify_all()
        except ConnectionClosed:
            pass  # Chrome ended; whoever waits is told below.
        finally:
            with self._changed:
                self._closed = True
                self._changed.notify_all()

    # Returns: What ``check`` returns once it is not None. Errors: ToolError after ``seconds``.
    @staticmethod
    def _until(check, seconds: float, what: str):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if (found := check()) is not None:
                return found
            time.sleep(0.05)
        raise ToolError(f"{what} did not answer within {seconds:.0f} s")

    # Returns: The result of one DevTools command. Errors: ToolError when it fails or Chrome ends.
    def call(self, method: str, **params) -> dict:
        with self._lock:
            self._n += 1
            n = self._n
            self._ws.send(json.dumps({"id": n, "method": method, "params": params, **(
                {"sessionId": self._session} if getattr(self, "_session", "") else {})}))
        with self._changed:
            if not self._changed.wait_for(lambda: n in self._answers or self._closed, WAIT):
                raise ToolError(f"the editor's browser did not answer {method}")
            if n not in self._answers:
                raise ToolError("the editor's browser has closed")
            m = self._answers.pop(n)
        if "error" in m:
            raise ToolError(m["error"].get("message") or method)
        return m["result"]

    # Returns: The value of ``script`` run in the page, as a click by the person would run it;
    #   what it promises, when it is a promise.
    def js(self, script: str):
        r = self.call("Runtime.evaluate", expression=script, userGesture=True,
                      returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            raise ToolError(f"the editor's page refused: {r['exceptionDetails'].get('text')}")
        return r["result"].get("value")

    # Returns: The first value of ``script`` in the page that is true. Errors: ToolError.
    def until(self, script: str, seconds: float = WAIT, what: str = "the editor"):
        return self._until(lambda: self.js(script) or None, seconds, what)

    # Presses the first control that matches ``selector`` (with exactly the words ``text``, when
    # given), once it is there and can be pressed.
    def press(self, selector: str, text: str | None = None) -> None:
        self.until(f"""(() => {{
          const b = [...document.querySelectorAll({json.dumps(selector)})].find(b => !b.disabled
            && ({json.dumps(text)} === null || b.textContent.trim() === {json.dumps(text)}));
          if (b) b.click();
          return !!b;
        }})()""", what=f"the editor's {text or selector}")

    # Forgets the events kept, before an action whose event is waited for.
    def forget(self) -> None:
        with self._changed:
            self._events.clear()

    # Returns: The params of the first kept event ``wanted`` accepts. Errors: ToolError.
    def event(self, wanted, what: str) -> dict:
        def found() -> dict | None:
            return next((e["params"] for e in self._events if wanted(e)), None)

        with self._changed:
            if not self._changed.wait_for(lambda: found() or self._closed, WAIT) or not found():
                raise ToolError(f"the editor did not {what}")
            return found()

    # Gives ``path`` to the file dialog the editor opened.
    def choose(self, path: Path) -> None:
        e = self.event(lambda e: e["method"] == "Page.fileChooserOpened", "ask for the file")
        self.call("DOM.setFileInputFiles", files=[str(path)], backendNodeId=e["backendNodeId"])

    # Moves the file the editor downloads now to ``path``.
    def keep(self, path: Path) -> None:
        e = self.event(lambda e: e["method"] == "Browser.downloadProgress"
                       and e["params"]["state"] != "inProgress", "save the file")
        if e["state"] != "completed":
            raise ToolError("the editor's download was cancelled")
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(self.downloads / e["guid"], path)


# The five file tools, each on the editor's own controls.
class Files:
    def __init__(self, tab: Tab) -> None:
        self.tab = tab

    # Takes away what the editor's error line said before, so the next one is this action's.
    def _clear(self) -> None:
        self.tab.until("(() => { const e = document.querySelector('.status-error');"
                       " e?.querySelector('button')?.click(); return !e; })()")

    # Waits until ``done`` is true in the page. Errors: ToolError with the editor's error line
    #   when that comes instead.
    def _unless_refused(self, done: str) -> None:
        said = self.tab.until(f"""(() => {{
          const e = document.querySelector('.status-error');
          return e ? 'refused: ' + e.firstChild.textContent.trim() : {done} ? 'done' : '';
        }})()""")
        if said != "done":
            raise ToolError(said.removeprefix("refused: "))

    # Returns: ``path`` as an existing file. Errors: ToolError.
    @staticmethod
    def _given(path: str) -> Path:
        p = Path(path).absolute()
        if not p.is_file():
            raise ToolError(f"there is no file {p}")
        return p

    # Returns: ``path`` as a file to write, ending in one of ``endings``. Errors: ToolError.
    @staticmethod
    def _to(path: str, *endings: str) -> Path:
        p = Path(path).absolute()
        if not p.name.lower().endswith(endings):
            raise ToolError(f"the path ends in {' or '.join(endings)}")
        return p

    def open_file(self, path: str, discard: bool = False) -> str:
        t, p = self.tab, self._given(path)
        if not p.name.lower().endswith((".json", ".yaml", ".yml")):
            raise ToolError("open_file takes a .homelab.json project or an old inventory.yaml")
        self._clear()
        t.js("window.haskapRead = false")
        dirty = t.js("!!document.querySelector('.file-name .dirty')")
        t.forget()
        t.press("button[aria-label='Open file…']")
        if dirty:
            t.until("!!document.querySelector('[role=alertdialog]')")
            if not discard:
                t.press("[role=alertdialog] .btn.ghost")
                raise ToolError("the diagram has changes not saved to a file: save_file first, "
                                "or pass discard: true")
            t.press("[role=alertdialog] .btn.danger-ghost")
        t.choose(p)
        self._unless_refused(
            f"window.haskapRead && document.querySelector('.file-text')?.textContent === {json.dumps(p.name)}")
        return f"Opened {p.name}."

    def save_file(self, path: str) -> str:
        p = self._to(path, ".homelab.json")
        self.tab.forget()
        self.tab.press("button[aria-label='Save file']")
        self.tab.keep(p)
        return f"Saved {p}."

    # Sets the open dialog's "Redact private details" switch to ``redacted``.
    def _redact(self, redacted: bool) -> None:
        self.tab.until(f"""(() => {{
          const c = [...document.querySelectorAll('[role=dialog] label.check')].find(
            l => l.textContent.includes('Redact private details'))?.querySelector('input');
          if (c && c.checked !== {json.dumps(redacted)}) c.click();
          return !!c && c.checked === {json.dumps(redacted)};
        }})()""", what="the editor's redaction switch")

    # Presses the open dialog's save button, keeps its file at ``path`` and closes the dialog.
    def _export(self, button: str, path: Path) -> None:
        self.tab.forget()
        self.tab.press("[role=dialog] .btn.primary", button)
        self.tab.keep(path)
        self.tab.press("[role=dialog] [data-close]")

    def export_image(self, path: str, redacted: bool = True, scale: float = 1.6,
                     colours: str = "haskap") -> str:
        t, p = self.tab, self._to(path, ".png", ".svg")
        if scale not in (1, 1.6, 2) or colours not in ("haskap", "editor"):
            raise ToolError("scale is 1, 1.6 or 2, and colours is haskap or editor")
        t.press(".view-switch button", "Diagram")
        t.press(".toolbar > .btn.primary", "Export image")
        t.press("[role=dialog] .segmented button", "SVG")
        self._redact(redacted)
        drawing = t.downloads / "drawing.svg"
        self._export("Export SVG", drawing)
        svg = drawing.read_text(encoding="utf-8")
        drawing.unlink()
        if colours == "haskap":
            found = theme.logos(svg)
            shades = t.js(f"({SHADES})({json.dumps(found)})")
            svg = theme.apply(svg, theme.read(os.environ.get("HASKAP_THEME", "")),
                              {src: s for src, s in zip(found, shades) if s})
        if p.suffix.lower() == ".svg":
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(svg, encoding="utf-8")
        else:
            t.forget()
            t.js(f"({PNG})({json.dumps(svg)}, {scale})")
            t.keep(p)
        return f"Exported {p}{'' if redacted else ', nothing redacted'}."

    def export_list(self, path: str, redacted: bool = True) -> str:
        t, p = self.tab, self._to(path, ".csv", ".md")
        kind = "Markdown" if p.suffix.lower() == ".md" else "CSV"
        t.js("[...document.querySelectorAll('.view-switch button')][1].click()")
        t.until("[...document.querySelectorAll('.toolbar > .btn')].some("
                "b => b.textContent.trim() === 'Export list')")
        try:
            if t.js("[...document.querySelectorAll('.toolbar > .btn')].find("
                    "b => b.textContent.trim() === 'Export list').disabled"):
                raise ToolError("the diagram has no devices to list yet")
            t.press(".toolbar > .btn", "Export list")
            t.press("[role=dialog] .segmented button", kind)
            self._redact(redacted)
            self._export(f"Save {kind}", p)
        finally:
            t.press(".view-switch button", "Diagram")
        return f"Exported {p}{'' if redacted else ', nothing redacted'}."

    def import_device_list(self, path: str) -> str:
        t, p = self.tab, self._given(path)
        self._clear()
        t.forget()
        t.press(".menu-anchor > button[aria-haspopup=menu]", "More")
        t.press("[role=menuitem]", "Import a device list (CSV or JSON)…")
        t.choose(p)
        self._unless_refused("!!document.querySelector('#devlist-title')")
        report = t.js("document.querySelector('[role=dialog] .modal-body').innerText")
        t.press("[role=dialog] .modal-foot .btn.primary")
        t.until("!document.querySelector('#devlist-title')")
        return report


# Returns: The MCP result that says ``text``, as an error when ``bad``.
def said(text: str, bad: bool) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": bad}


# Homelab Diagram's server, its tab and its own MCP bridge, for one run.
class Editor:
    # Starts the bridge at once (it answers what tools there are by itself) and the server and
    # its tab beside it; the first call waits for them.
    def __init__(self, server: str, chrome: str) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="homelab-diagram-"))
        self.log = (self.folder.parent / "homelab-diagram.log").open("ab")
        # (Reads no system culture data, so it needs no ICU library where it runs.)
        env = {**os.environ, "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1",
               "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "NO_PROXY": "127.0.0.1,localhost",
               "no_proxy": "127.0.0.1,localhost"}
        port = _free_port()
        self.url = f"http://127.0.0.1:{port}/"
        self.files: Files | None = None
        self.failed = ""
        self.ready = threading.Event()
        self._one = threading.Lock()
        self.server = subprocess.Popen([server, "--port", str(port), "--no-browser"], env=env,
                                       stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log)
        atexit.register(_stop, self.server)
        self.bridge = subprocess.Popen([server, "--mcp-stdio", "--url", f"{self.url}mcp"],
                                       env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=self.log)
        atexit.register(_stop, self.bridge)
        threading.Thread(target=self._open, args=(chrome,), daemon=True).start()

    # Opens the tab once the server answers; says why in ``failed`` when it cannot.
    def _open(self, chrome: str) -> None:
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def answers() -> bool | None:
            if self.server.poll() is not None:
                raise RuntimeError("its server ended as it started")
            try:
                return direct.open(f"{self.url}api/ping", timeout=2).status == 200 or None
            except OSError:
                return None

        try:
            Tab._until(answers, START_TIMEOUT, "its server")
            self.files = Files(Tab(chrome, self.url, self.folder, self.log))
        except Exception as e:  # noqa: BLE001 (whatever it is, each call then says it)
            self.failed = f"Homelab Diagram did not start: {e}"
        finally:
            self.ready.set()

    # Returns: The MCP result of the file tool ``name`` with ``args``.
    def run(self, name: str, args: dict) -> dict:
        self.ready.wait(2 * START_TIMEOUT)
        try:
            if self.files is None:
                raise ToolError(self.failed or "Homelab Diagram is still starting")
            with self._one:
                text, bad = getattr(self.files, name)(**args), False
        except ToolError as e:
            text, bad = str(e), True
        except (TypeError, OSError) as e:
            text, bad = f"{name}: {e}", True
        return said(text, bad)


# Relays MCP between the host (stdin, stdout) and the project's own bridge, a message a line:
# the list of tools gets this file's added, and their calls are answered here.
def relay(editor: Editor) -> None:
    out, listing, mine = threading.Lock(), set(), {t["name"] for t in TOOLS}

    # Writes one message to the host.
    def say(message: bytes) -> None:
        with out:
            sys.stdout.buffer.write(message.rstrip(b"\r\n") + b"\n")
            sys.stdout.buffer.flush()

    # Answers a call of one of this file's own tools.
    def answer(m: dict) -> None:
        params = m["params"]
        say(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": editor.run(
            params["name"], params.get("arguments") or {})}).encode())

    # Carries the bridge's messages to the host, with this file's tools in its list.
    def back() -> None:
        for line in editor.bridge.stdout:
            m = json.loads(line)
            if "result" in m and m.get("id") in listing:
                listing.discard(m["id"])
                m["result"]["tools"] += TOOLS
                line = json.dumps(m).encode()
            say(line)

    threading.Thread(target=back, daemon=True).start()
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        m = json.loads(line)
        if m.get("method") == "tools/list":
            listing.add(m["id"])
        elif m.get("method") == "tools/call":
            if (m.get("params") or {}).get("name") in mine:
                threading.Thread(target=answer, args=(m,), daemon=True).start()
                continue
            editor.ready.wait(2 * START_TIMEOUT)
            if editor.failed:
                say(json.dumps({"jsonrpc": "2.0", "id": m["id"],
                                "result": said(editor.failed, True)}).encode())
                continue
        editor.bridge.stdin.write(line)
        editor.bridge.stdin.flush()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.exit("usage: serve.py SERVER CHROME")
    # (Windows' builds of both end in .exe.)
    editor = Editor(*(f"{a}.exe" if sys.platform == "win32" else a for a in argv))
    try:
        relay(editor)
    finally:
        for proc in (editor.bridge, editor.server):
            _stop(proc)
        if editor.files is not None:
            _stop(editor.files.tab.proc)
        shutil.rmtree(editor.folder, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
