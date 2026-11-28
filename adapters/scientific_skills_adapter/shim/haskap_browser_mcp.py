# adapters/scientific_skills_adapter/shim/haskap_browser_mcp.py
# Purpose: The browser tools Scientific Skills' fictiv and ginkgo-cloud-lab skills ask for ("a
#   browser-automation tool" with page text, find, JavaScript, file upload and screenshots; the
#   tools of their original host, Claude in Chrome), served over stdio as an MCP server to the
#   pack's host agent, on the browser Haskap runs for the run in a jail of its own and reaches
#   only through its browser relay (harness.runtime.browser_relay, at HASKAP_BROWSER_CDP): every
#   page is checked, counted and recorded, and a login, a payment or a purchase waits for the
#   person's Allow on the run's page, whatever the approval mode. With them, a live view of that
#   browser for the person (browser_handover): a page served on this jail's loopback (port
#   HASKAP_SIGNIN_PORT, 7690), opened by the person from the run's page as its live preview
#   (manifest sandbox.preview), where they sign in to the site themselves, or type a card into
#   the site's own payment form, while the agent's browser tools wait. Its sign-in is kept in
#   the browser's profile where the run keeps one.
# Used by: the scientific-skills pack's MCP server "browser" (its manifest pack.mcp, started by
#   its host agent: harness.entries.packs.mcp_servers), tests/entries/test_scientific_skills.py.
#
#   haskap_browser_mcp.py
#
# Run by the pack's own environment's Python with -I (websockets for the browser's DevTools
# Protocol, aiohttp for the live view). stdout is the MCP protocol (JSON-RPC, one message a
# line) and carries nothing else. It calls no model and reaches nothing but the relay.

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import time
import urllib.request

CDP = os.environ.get("HASKAP_BROWSER_CDP") or "http://127.0.0.1:9222"
VIEW_PORT = int(os.environ.get("HASKAP_SIGNIN_PORT") or 7690)
PROTOCOL = "2025-06-18"
TEXT_LIMIT = 40000
RESULT_LIMIT = 20000
LOAD_TIMEOUT = 30.0
FIND_LIMIT = 60
# How long one browser_handover call waits for the person's Done (each call; the agent calls
# it again to go on waiting), and how long the view stays open without them.
WAIT_MOST = 50
VIEW_FOR_S = 1800


class CdpError(Exception):
    pass


def _log(*a) -> None:
    print("haskap-browser:", *a, file=sys.stderr, flush=True)


# The browser at the relay: one DevTools connection, a session on each tab it works on.
class Browser:
    def __init__(self, endpoint: str = CDP) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.ws = None
        self.n = 0
        self.pending: dict[int, asyncio.Future] = {}
        self.handlers: list = []
        self.sessions: dict[str, str] = {}
        self.current = ""
        self.refs: dict[int, tuple[str, int]] = {}
        self.dialog: dict | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        if self.ws is not None:
            return
        from websockets.asyncio.client import connect

        def version() -> dict:
            with urllib.request.urlopen(self.endpoint + "/json/version", timeout=10) as r:
                return json.loads(r.read())

        try:
            url = (await asyncio.to_thread(version))["webSocketDebuggerUrl"]
        except Exception as exc:
            raise CdpError(f"Haskap's browser is not reachable at {self.endpoint}: {exc}") from exc
        self.ws = await connect(url, max_size=None, compression=None, ping_interval=None)
        asyncio.get_running_loop().create_task(self._read())
        await self.call("Target.setDiscoverTargets", {"discover": True})

    async def _read(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if "id" in msg:
                    f = self.pending.pop(msg["id"], None)
                    if f is not None and not f.done():
                        f.set_result(msg)
                    continue
                self._event(msg)
        except Exception as exc:  # noqa: BLE001 - the connection ended
            _log("the browser's connection ended:", exc)
        finally:
            self.ws = None
            for f in self.pending.values():
                if not f.done():
                    f.set_exception(CdpError("the browser's connection ended"))
            self.pending.clear()
            self.sessions.clear()

    def _event(self, msg: dict) -> None:
        method, p = msg.get("method", ""), msg.get("params") or {}
        if method == "Target.targetDestroyed":
            self.sessions.pop(p.get("targetId", ""), None)
            if self.current == p.get("targetId"):
                self.current = ""
        elif method == "Target.detachedFromTarget":
            for t, s in list(self.sessions.items()):
                if s == p.get("sessionId"):
                    self.sessions.pop(t, None)
        elif method == "Page.javascriptDialogOpening":
            self.dialog = {"type": p.get("type"), "message": p.get("message"),
                           "session": msg.get("sessionId", "")}
        elif method == "Page.javascriptDialogClosed":
            self.dialog = None
        for h in list(self.handlers):
            with contextlib.suppress(Exception):
                h(method, p, msg.get("sessionId", ""))

    async def call(self, method: str, params: dict | None = None, session: str = "",
                   timeout: float = 30.0) -> dict:
        await self.connect()
        self.n += 1
        n = self.n
        f = asyncio.get_running_loop().create_future()
        self.pending[n] = f
        msg = {"id": n, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        await self.ws.send(json.dumps(msg))
        try:
            got = await asyncio.wait_for(f, timeout)
        finally:
            self.pending.pop(n, None)
        if "error" in got:
            raise CdpError(str((got["error"] or {}).get("message") or got["error"]))
        return got.get("result") or {}

    async def tabs(self) -> list[dict]:
        got = await self.call("Target.getTargets")
        return [t for t in got.get("targetInfos", []) if t.get("type") == "page"]

    # Returns: The session on the tab it works on (the one chosen, else the first, else a new
    #   blank one), attached and set up.
    async def page(self) -> str:
        await self.connect()
        tabs = await self.tabs()
        ids = [t["targetId"] for t in tabs]
        if self.current not in ids:
            self.current = ids[0] if ids else (await self.call(
                "Target.createTarget", {"url": "about:blank"}))["targetId"]
        return await self.attach(self.current)

    async def attach(self, target: str) -> str:
        if target in self.sessions:
            return self.sessions[target]
        sid = (await self.call("Target.attachToTarget",
                               {"targetId": target, "flatten": True}))["sessionId"]
        self.sessions[target] = sid
        for m in ("Page.enable", "DOM.enable"):
            with contextlib.suppress(CdpError):
                await self.call(m, session=sid)
        return sid

    # Waits for ``sid``'s page to load after ``start`` (an awaitable that navigates).
    async def loaded(self, sid: str, start) -> None:
        done = asyncio.get_running_loop().create_future()

        def on(method, p, s):
            if s == sid and method == "Page.loadEventFired" and not done.done():
                done.set_result(True)

        self.handlers.append(on)
        try:
            await start
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(done, LOAD_TIMEOUT)
        finally:
            self.handlers.remove(on)

    async def evaluate(self, sid: str, expression: str, by_value: bool = True) -> dict:
        got = await self.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": by_value, "awaitPromise": True,
            "userGesture": True, "replMode": True}, sid, timeout=60)
        if got.get("exceptionDetails"):
            d = got["exceptionDetails"]
            why = ((d.get("exception") or {}).get("description") or d.get("text") or "error")
            raise CdpError(f"the page's JavaScript failed: {why[:2000]}")
        return got.get("result") or {}

    async def where(self, sid: str) -> str:
        r = await self.evaluate(sid, "JSON.stringify([location.href, document.title])")
        url, title = json.loads(r.get("value") or '["", ""]')
        return f"{title} ({url})" if title else url

    # Returns: The backend node of ``ref`` (from browser_find) or ``selector`` (CSS) on ``sid``.
    async def node(self, sid: str, ref=None, selector: str = "") -> int:
        if ref is not None and str(ref).strip():
            got = self.refs.get(int(ref))
            if got is None or got[0] != sid:
                raise CdpError(f"no element {ref} on this page: call browser_find again")
            return got[1]
        if not selector:
            raise CdpError("name the element: its ref from browser_find, or a CSS selector")
        r = await self.evaluate(sid, f"document.querySelector({json.dumps(selector)})",
                                by_value=False)
        if not r.get("objectId"):
            raise CdpError(f"nothing on the page matches {selector!r}")
        d = await self.call("DOM.describeNode", {"objectId": r["objectId"]}, sid)
        return int(d["node"]["backendNodeId"])

    async def centre(self, sid: str, node: int) -> tuple[float, float]:
        with contextlib.suppress(CdpError):
            await self.call("DOM.scrollIntoViewIfNeeded", {"backendNodeId": node}, sid)
        quads = (await self.call("DOM.getContentQuads", {"backendNodeId": node}, sid)).get(
            "quads") or []
        if not quads:
            raise CdpError("that element is not shown on the page (no box to click)")
        q = quads[0]
        return sum(q[0::2]) / 4, sum(q[1::2]) / 4

    async def click_at(self, sid: str, x: float, y: float, count: int = 1) -> None:
        base = {"x": x, "y": y, "button": "left", "clickCount": count}
        await self.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y}, sid)
        await self.call("Input.dispatchMouseEvent", {"type": "mousePressed", **base}, sid)
        await self.call("Input.dispatchMouseEvent", {"type": "mouseReleased", **base}, sid)

    async def key(self, sid: str, name: str) -> None:
        k = KEYS.get(name.lower())
        if k is None and len(name) == 1:
            await self.call("Input.dispatchKeyEvent", {"type": "keyDown", "text": name,
                                                       "key": name}, sid)
            await self.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": name}, sid)
            return
        if k is None:
            raise CdpError(f"no key {name!r} (one of {', '.join(sorted(KEYS))}, or a character)")
        key, code, vk, text = k
        down = {"type": "keyDown" if text else "rawKeyDown", "key": key, "code": code,
                "windowsVirtualKeyCode": vk, **({"text": text} if text else {})}
        await self.call("Input.dispatchKeyEvent", down, sid)
        await self.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code,
                                                   "windowsVirtualKeyCode": vk}, sid)


# Named keys: (key, code, Windows virtual key code, the text it types).
KEYS = {"enter": ("Enter", "Enter", 13, "\r"), "tab": ("Tab", "Tab", 9, ""),
        "escape": ("Escape", "Escape", 27, ""), "backspace": ("Backspace", "Backspace", 8, ""),
        "delete": ("Delete", "Delete", 46, ""), "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
        "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
        "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""),
        "arrowright": ("ArrowRight", "ArrowRight", 39, ""), "home": ("Home", "Home", 36, ""),
        "end": ("End", "End", 35, ""), "pageup": ("PageUp", "PageUp", 33, ""),
        "pagedown": ("PageDown", "PageDown", 34, ""), "space": (" ", "Space", 32, " ")}

# The page's elements browser_find looks among, and what it says of each (run in the page).
FIND_JS = r"""
(q) => {
  q = (q || '').toLowerCase().trim();
  const sel = 'a,button,input,select,textarea,label,summary,option,[role],[onclick],' +
              '[tabindex],[contenteditable=""],[contenteditable=true],h1,h2,h3';
  const out = [];
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    const file = el.tagName === 'INPUT' && el.type === 'file';
    if (!file && (r.width === 0 || r.height === 0)) continue;
    // (The value of a password or card field is never read.)
    const secret = el.tagName === 'INPUT' && (el.type === 'password' ||
                   (el.getAttribute('autocomplete') || '').toLowerCase().startsWith('cc-'));
    const words = [el.innerText, secret ? '' : el.value, el.getAttribute('aria-label'),
                   el.placeholder, el.name, el.title, el.alt, el.id].filter(Boolean).join(' ')
                   .replace(/\s+/g, ' ').trim();
    if (q && !words.toLowerCase().includes(q)) continue;
    out.push(el);
    if (out.length >= LIMIT) break;
  }
  return out;
}
""".replace("LIMIT", str(FIND_LIMIT))
DESCRIBE_JS = r"""
function () {
  const el = this, t = el.tagName.toLowerCase();
  const secret = t === 'input' && (el.type === 'password' ||
                 (el.getAttribute('autocomplete') || '').toLowerCase().startsWith('cc-'));
  const text = (el.innerText || (secret ? '' : el.value) || el.getAttribute('aria-label') ||
                el.placeholder || el.name || el.title || el.alt || '').replace(/\s+/g, ' ').trim().slice(0, 120);
  const kind = el.getAttribute('role') || (t === 'input' ? 'input ' + (el.type || 'text') : t);
  const r = el.getBoundingClientRect();
  return [kind, text, el.disabled ? 'disabled' : '', r.width === 0 ? 'hidden' : '',
          el.type === 'password' ? 'password' : ''].filter(Boolean).join(' | ');
}
"""


# The live view the person opens from the run's page: what the browser's tab shows, their
# clicks and keys sent to it, while the agent's tools wait.
class Handover:
    def __init__(self, browser: Browser, port: int = VIEW_PORT) -> None:
        self.b, self.port = browser, port
        self.open_since = 0.0
        self.reason = ""
        self.done = asyncio.Event()
        self.runner = None
        self.socks: set = set()
        self.screencast = ""
        self.ended_why = ""
        self._cast_lock = asyncio.Lock()

    @property
    def active(self) -> bool:
        if self.open_since and time.monotonic() - self.open_since > VIEW_FOR_S:
            self.ended_why = "the view was left open too long"
            self.open_since = 0.0
            self.done.set()
        return bool(self.open_since) and not self.done.is_set()

    async def start(self, reason: str) -> None:
        if self.active:
            self.reason = reason or self.reason
            return
        self.reason, self.done, self.ended_why = reason, asyncio.Event(), ""
        self.open_since = time.monotonic()
        if self.runner is None:
            from aiohttp import web

            app = web.Application()
            app.router.add_get("/", self._index)
            app.router.add_get("/ws", self._ws)
            self.runner = web.AppRunner(app, access_log=None)
            await self.runner.setup()
            await web.TCPSite(self.runner, "127.0.0.1", self.port).start()
            self.b.handlers.append(self._frame)

    def finish(self, why: str = "") -> None:
        self.ended_why = why
        self.open_since = 0.0
        self.done.set()
        asyncio.get_running_loop().create_task(self._stop_cast())

    # Only this computer's preview of it: a request for another host (a name rebound to
    # loopback) or from another page is refused.
    def _ours(self, request) -> bool:
        ok = (f"127.0.0.1:{self.port}", f"localhost:{self.port}")
        origin = request.headers.get("Origin")
        return request.host in ok and (origin is None or origin in {f"http://{h}" for h in ok})

    async def _index(self, request):
        from aiohttp import web

        if not self._ours(request):
            return web.Response(status=403, text="refused\n")
        return web.Response(text=VIEW_HTML.replace("{{REASON}}", _html(self.reason)),
                            content_type="text/html",
                            headers={"Cache-Control": "no-store",
                                     "Content-Security-Policy": "default-src 'self'; "
                                     "img-src data:; style-src 'unsafe-inline'; "
                                     "script-src 'unsafe-inline'; connect-src 'self'"})

    async def _ws(self, request):
        from aiohttp import WSMsgType, web

        if not self._ours(request):
            return web.Response(status=403, text="refused\n")
        ws = web.WebSocketResponse(max_msg_size=1 << 20)
        await ws.prepare(request)
        self.socks.add(ws)
        try:
            await self._cast()
            await ws.send_str(json.dumps({"t": "state", "active": self.active,
                                          "reason": self.reason}))
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                with contextlib.suppress(Exception):
                    await self._input(json.loads(msg.data), ws)
        finally:
            self.socks.discard(ws)
        return ws

    # Streams the current tab to the view: a picture of it now (a page that does not change
    # paints no frame, and the browser answers the screencast only with its first frame),
    # then its screencast's frames as it changes.
    async def _cast(self) -> None:
        async with self._cast_lock:
            sid = await self.b.page()
            if self.screencast != sid:
                await self._stop_cast()
                self.screencast = sid
                asyncio.get_running_loop().create_task(self._start_cast(sid))
            await self._picture(sid)

    async def _start_cast(self, sid: str) -> None:
        with contextlib.suppress(Exception):
            await self.b.call("Page.startScreencast", {
                "format": "jpeg", "quality": 70, "maxWidth": 1600, "maxHeight": 1200}, sid,
                timeout=VIEW_FOR_S)

    async def _picture(self, sid: str) -> None:
        with contextlib.suppress(Exception):
            shot = await self.b.call("Page.captureScreenshot", {"format": "jpeg",
                                                                "quality": 70}, sid)
            m = (await self.b.call("Page.getLayoutMetrics", session=sid)).get(
                "cssVisualViewport") or {}
            doc = json.dumps({"t": "frame", "data": shot.get("data", ""),
                              "w": m.get("clientWidth"), "h": m.get("clientHeight")})
            for ws in list(self.socks):
                await ws.send_str(doc)

    async def _stop_cast(self) -> None:
        if self.screencast:
            with contextlib.suppress(Exception):
                await self.b.call("Page.stopScreencast", session=self.screencast)
            self.screencast = ""

    def _frame(self, method, p, sid) -> None:
        if method != "Page.screencastFrame" or sid != self.screencast:
            return
        loop = asyncio.get_running_loop()
        loop.create_task(self.b.call("Page.screencastFrameAck", {"sessionId": p["sessionId"]},
                                     sid))
        meta = p.get("metadata") or {}
        doc = json.dumps({"t": "frame", "data": p.get("data", ""),
                          "w": meta.get("deviceWidth"), "h": meta.get("deviceHeight")})
        for ws in list(self.socks):
            loop.create_task(ws.send_str(doc))

    async def _input(self, m: dict, ws) -> None:
        t = m.get("t")
        if t == "done":
            self.finish()
            await ws.send_str(json.dumps({"t": "state", "active": False}))
            return
        if not self.active:
            return
        sid = await self.b.page()
        if t == "mouse":
            kind = m.get("type")
            if kind not in ("mousePressed", "mouseReleased", "mouseMoved"):
                return
            ev = {"type": kind, "x": float(m["x"]), "y": float(m["y"]),
                  "button": "left" if kind != "mouseMoved" else "none",
                  "clickCount": int(m.get("count") or 1) if kind != "mouseMoved" else 0}
            await self.b.call("Input.dispatchMouseEvent", ev, sid)
        elif t == "wheel":
            await self.b.call("Input.dispatchMouseEvent", {
                "type": "mouseWheel", "x": float(m["x"]), "y": float(m["y"]),
                "deltaX": float(m.get("dx") or 0), "deltaY": float(m.get("dy") or 0)}, sid)
        elif t == "text":
            await self.b.call("Input.insertText", {"text": str(m.get("text") or "")[:4096]},
                              sid)
        elif t == "key":
            await self.b.key(sid, str(m.get("key") or ""))
        elif t == "go":
            url = str(m.get("url") or "").strip()
            if url and "://" not in url:
                url = "https://" + url
            await self.b.call("Page.navigate", {"url": url}, sid)
        elif t == "back":
            await self.b.evaluate(sid, "history.back()")
        elif t == "tab":
            tabs = await self.b.tabs()
            i = int(m.get("index") or 0)
            if 0 <= i < len(tabs):
                self.b.current = tabs[i]["targetId"]
                await self._cast()


def _html(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


VIEW_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Browser hand-over</title>
<style>
:root{--bg:#f6f6f4;--fg:#1d1d1b;--muted:#5d5d58;--line:#d8d8d2;--accent:#2f5d50}
@media (prefers-color-scheme:dark){:root{--bg:#1b1c1b;--fg:#ecece8;--muted:#a3a39c;
--line:#3a3b39;--accent:#7fb8a6}}
body{margin:0;background:var(--bg);color:var(--fg);font:14px system-ui,sans-serif}
header{display:flex;gap:8px;align-items:center;padding:8px 12px;border-bottom:1px solid
var(--line);flex-wrap:wrap}
header p{margin:0;flex:1 1 320px;color:var(--muted)}
input{flex:1 1 280px;padding:6px 8px;border:1px solid var(--line);border-radius:6px;
background:transparent;color:var(--fg)}
button{padding:6px 12px;border-radius:6px;border:1px solid var(--line);background:transparent;
color:var(--fg);cursor:pointer}
button.done{background:var(--accent);color:var(--bg);border-color:var(--accent)}
#screen{display:block;max-width:100%;margin:8px auto;outline:none;cursor:default}
#ended{display:none;padding:24px;text-align:center}
</style></head><body>
<header><p>{{REASON}} Click into the page and type here; the agent's browser tools wait
while this view is open. A sign-in or a payment still asks you to Allow it on the run's
page.</p>
<button id="back">Back</button><input id="url" placeholder="Open an address (https://...)">
<button id="go">Open</button><select id="tabs"></select>
<button class="done" id="done">Done: hand back to the agent</button></header>
<img id="screen" tabindex="0" alt="The browser's page">
<div id="ended">Handed back to the agent. You can close this view.</div>
<script>
const ws=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/ws');
const img=document.getElementById('screen');let W=0,H=0;
const send=m=>ws.readyState===1&&ws.send(JSON.stringify(m));
ws.onmessage=e=>{const m=JSON.parse(e.data);
 if(m.t==='frame'){img.src='data:image/jpeg;base64,'+m.data;W=m.w;H=m.h}
 if(m.t==='state'&&!m.active){img.style.display='none';
  document.getElementById('ended').style.display='block'}};
const at=e=>{const r=img.getBoundingClientRect();
 return {x:(e.clientX-r.left)*(W||img.naturalWidth)/r.width,
         y:(e.clientY-r.top)*(H||img.naturalHeight)/r.height}};
img.addEventListener('mousedown',e=>{e.preventDefault();img.focus();
 send({t:'mouse',type:'mousePressed',count:e.detail||1,...at(e)})});
img.addEventListener('mouseup',e=>send({t:'mouse',type:'mouseReleased',count:e.detail||1,...at(e)}));
let last=0;img.addEventListener('mousemove',e=>{const n=Date.now();if(n-last>50){last=n;
 send({t:'mouse',type:'mouseMoved',...at(e)})}});
img.addEventListener('wheel',e=>{e.preventDefault();send({t:'wheel',dx:e.deltaX,dy:e.deltaY,...at(e)})},
 {passive:false});
img.addEventListener('keydown',e=>{if(e.ctrlKey||e.metaKey){return}e.preventDefault();
 if(e.key.length===1){send({t:'text',text:e.key})}else{send({t:'key',key:e.key})}});
img.addEventListener('paste',e=>{send({t:'text',text:e.clipboardData.getData('text')})});
document.addEventListener('paste',e=>{if(document.activeElement===img){
 send({t:'text',text:e.clipboardData.getData('text')});e.preventDefault()}});
document.getElementById('go').onclick=()=>send({t:'go',url:document.getElementById('url').value});
document.getElementById('url').addEventListener('keydown',e=>{if(e.key==='Enter')
 send({t:'go',url:e.target.value})});
document.getElementById('back').onclick=()=>send({t:'back'});
document.getElementById('done').onclick=()=>send({t:'done'});
</script></body></html>
"""


# ------------------------------------------------------------------ its tools

def _schema(props: dict, required: tuple = ()) -> dict:
    return {"type": "object", "properties": props, "required": list(required),
            "additionalProperties": False}


_REF = {"ref": {"type": "integer", "description": "The element's ref from browser_find"},
        "selector": {"type": "string", "description": "Or a CSS selector for it"}}
TOOLS = [
    {"name": "browser_navigate", "description": "Opens an address in the current tab (a new "
     "tab with new_tab) and waits for it to load.",
     "inputSchema": _schema({"url": {"type": "string"}, "new_tab": {"type": "boolean"}},
                            ("url",))},
    {"name": "browser_get_page_text", "description": "The current page's visible text, with "
     "its address and title.", "inputSchema": _schema({})},
    {"name": "browser_find", "description": "Finds the page's buttons, links, fields, labels, "
     "headings and file inputs whose text, label, placeholder or name contains the words "
     "(all of them when none), each with a ref for browser_click, browser_type, "
     "browser_select and browser_upload.",
     "inputSchema": _schema({"text": {"type": "string"}})},
    {"name": "browser_click", "description": "Clicks an element (by ref or selector) or a point "
     "of the page (x, y in CSS pixels of the screenshot).",
     "inputSchema": _schema({**_REF, "x": {"type": "number"}, "y": {"type": "number"},
                             "double": {"type": "boolean"}})},
    {"name": "browser_type", "description": "Types text into a field (by ref or selector; "
     "the focused one when neither), clearing it first unless append; submit presses Enter.",
     "inputSchema": _schema({**_REF, "text": {"type": "string"},
                             "append": {"type": "boolean"}, "submit": {"type": "boolean"}},
                            ("text",))},
    {"name": "browser_select", "description": "Chooses an option of a <select> (by ref or "
     "selector) by its value or its text.",
     "inputSchema": _schema({**_REF, "option": {"type": "string"}}, ("option",))},
    {"name": "browser_press_key", "description": "Presses a key: Enter, Tab, Escape, "
     "Backspace, Delete, ArrowUp/Down/Left/Right, Home, End, PageUp, PageDown, Space, or a "
     "character.", "inputSchema": _schema({"key": {"type": "string"}}, ("key",))},
    {"name": "browser_javascript", "description": "Runs JavaScript in the page and returns "
     "its result as JSON (top-level await allowed; the value of the last expression).",
     "inputSchema": _schema({"code": {"type": "string"}}, ("code",))},
    {"name": "browser_upload", "description": "Sets files on a file input (by ref or "
     "selector; a hidden input[type=file] too): absolute paths of files of the working copy "
     "or the run's other upload folders.",
     "inputSchema": _schema({**_REF, "paths": {"type": "array", "items": {"type": "string"}}},
                            ("paths",))},
    {"name": "browser_screenshot", "description": "A picture of what the current tab shows.",
     "inputSchema": _schema({"full_page": {"type": "boolean"}})},
    {"name": "browser_tabs", "description": "Lists the tabs (action list), or selects, opens "
     "or closes one (select, new, close, with its index or the new tab's url).",
     "inputSchema": _schema({"action": {"type": "string", "enum": ["list", "select", "new",
                                                                   "close"]},
                             "index": {"type": "integer"}, "url": {"type": "string"}})},
    {"name": "browser_wait", "description": "Waits up to 30 seconds, or until the page's "
     "text contains the words given.",
     "inputSchema": _schema({"seconds": {"type": "number"}, "text": {"type": "string"}})},
    {"name": "browser_dialog", "description": "Answers the page's open alert, confirm or "
     "prompt (accept or dismiss, with the prompt's text).",
     "inputSchema": _schema({"accept": {"type": "boolean"}, "prompt_text": {"type": "string"}},
                            ("accept",))},
    {"name": "browser_handover", "description": "Hands the browser to the person in a live "
     "view they open from the run's page (its preview, port " + str(VIEW_PORT) + "): for "
     "them to sign in to the site themselves, or type a card into its payment form; never "
     "ask for or type their password or card yourself. Say why in reason. Each call waits up "
     "to wait_s seconds (most " + str(WAIT_MOST) + ") for them to press Done and says "
     "whether they have; call it again to go on waiting. Your other browser tools wait "
     "while the view is open.",
     "inputSchema": _schema({"reason": {"type": "string"}, "url": {"type": "string"},
                             "wait_s": {"type": "number"}})},
]


class Server:
    def __init__(self, browser: Browser | None = None, port: int = VIEW_PORT) -> None:
        self.b = browser or Browser()
        self.view = Handover(self.b, port)

    async def tool(self, name: str, a: dict) -> list[dict]:
        if name == "browser_handover":
            return await self._handover(a)
        if self.view.active:
            return _text("The person has the browser in the live view now (browser_handover); "
                         "call browser_handover again to wait for them to press Done.")
        async with self.b._lock:
            return await getattr(self, "_" + name.removeprefix("browser_"))(a)

    async def _navigate(self, a: dict) -> list[dict]:
        if a.get("new_tab"):
            self.b.current = (await self.b.call("Target.createTarget",
                                                {"url": "about:blank"}))["targetId"]
        sid = await self.b.page()
        out: dict = {}

        async def go():
            out.update(await self.b.call("Page.navigate", {"url": str(a["url"])}, sid))

        await self.b.loaded(sid, go())
        if out.get("errorText"):
            raise CdpError(f"the page did not open: {out['errorText']}")
        return _text("Opened " + await self.b.where(sid))

    async def _get_page_text(self, a: dict) -> list[dict]:
        sid = await self.b.page()
        text = (await self.b.evaluate(sid, "document.body ? document.body.innerText : ''")
                ).get("value") or ""
        cut = "" if len(text) <= TEXT_LIMIT else f"\n[... {len(text) - TEXT_LIMIT} more characters]"
        return _text(f"{await self.b.where(sid)}\n\n{text[:TEXT_LIMIT]}{cut}")

    async def _find(self, a: dict) -> list[dict]:
        sid = await self.b.page()
        arr = await self.b.call("Runtime.evaluate", {
            "expression": f"({FIND_JS})({json.dumps(str(a.get('text') or ''))})",
            "returnByValue": False}, sid)
        oid = (arr.get("result") or {}).get("objectId")
        if not oid:
            return _text("Nothing found.")
        props = (await self.b.call("Runtime.getProperties", {"objectId": oid,
                                                             "ownProperties": True}, sid))
        rows = []
        self.b.refs = {k: v for k, v in self.b.refs.items() if v[0] != sid}
        for p in props.get("result", []):
            if not p.get("name", "").isdigit():
                continue
            el = (p.get("value") or {}).get("objectId")
            if not el:
                continue
            node = int((await self.b.call("DOM.describeNode", {"objectId": el}, sid))["node"][
                "backendNodeId"])
            said = (await self.b.call("Runtime.callFunctionOn", {
                "objectId": el, "functionDeclaration": DESCRIBE_JS, "returnByValue": True},
                sid)).get("result", {}).get("value", "")
            ref = len(self.b.refs) + 1
            while ref in self.b.refs:
                ref += 1
            self.b.refs[ref] = (sid, node)
            rows.append(f"[{ref}] {said}")
        return _text("\n".join(rows) or "Nothing found.")

    async def _click(self, a: dict) -> list[dict]:
        sid = await self.b.page()
        if a.get("x") is not None and a.get("y") is not None:
            x, y = float(a["x"]), float(a["y"])
        else:
            x, y = await self.b.centre(sid, await self.b.node(sid, a.get("ref"),
                                                              a.get("selector", "")))
        await self.b.click_at(sid, x, y, 2 if a.get("double") else 1)
        await asyncio.sleep(0.5)
        return _text(f"Clicked at ({x:.0f}, {y:.0f}); now on {await self.b.where(sid)}")

    async def _type(self, a: dict) -> list[dict]:
        sid = await self.b.page()
        if a.get("ref") is not None or a.get("selector"):
            node = await self.b.node(sid, a.get("ref"), a.get("selector", ""))
            await self.b.call("DOM.focus", {"backendNodeId": node}, sid)
            if not a.get("append"):
                obj = (await self.b.call("DOM.resolveNode", {"backendNodeId": node}, sid))[
                    "object"]["objectId"]
                await self.b.call("Runtime.callFunctionOn", {
                    "objectId": obj, "functionDeclaration":
                    "function(){if('value' in this){this.select&&this.select();}"
                    "else{const r=document.createRange();r.selectNodeContents(this);"
                    "const s=getSelection();s.removeAllRanges();s.addRange(r);}}"}, sid)
                await self.b.key(sid, "Delete")
        await self.b.call("Input.insertText", {"text": str(a["text"])}, sid)
        if a.get("submit"):
            await self.b.key(sid, "Enter")
            await asyncio.sleep(0.5)
        return _text("Typed.")

    async def _select(self, a: dict) -> list[dict]:
        sid = await self.b.page()
        node = await self.b.node(sid, a.get("ref"), a.get("selector", ""))
        obj = (await self.b.call("DOM.resolveNode", {"backendNodeId": node}, sid))["object"][
            "objectId"]
        got = await self.b.call("Runtime.callFunctionOn", {
            "objectId": obj, "returnByValue": True, "arguments": [{"value": str(a["option"])}],
            "functionDeclaration": "function(o){if(!this.options)return 'not a select';"
            "const want=o.trim().toLowerCase();for(const op of this.options){"
            "if(op.value===o||op.text.trim().toLowerCase()===want){this.value=op.value;"
            "this.dispatchEvent(new Event('input',{bubbles:true}));"
            "this.dispatchEvent(new Event('change',{bubbles:true}));return 'chose '+op.text}}"
            "return 'no option '+o+' (it has: '+[...this.options].map(x=>x.text).join(', ')+')'}"},
            sid)
        return _text(str((got.get("result") or {}).get("value")))

    async def _press_key(self, a: dict) -> list[dict]:
        sid = await self.b.page()
        await self.b.key(sid, str(a["key"]))
        return _text("Pressed " + str(a["key"]))

    async def _javascript(self, a: dict) -> list[dict]:
        sid = await self.b.page()
        r = await self.b.evaluate(sid, str(a["code"]))
        v = r.get("value", r.get("description", r.get("type")))
        s = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        if s is not None and len(s) > RESULT_LIMIT:
            s = s[:RESULT_LIMIT] + f"\n[... {len(s) - RESULT_LIMIT} more characters]"
        return _text("undefined" if s is None else s)

    async def _upload(self, a: dict) -> list[dict]:
        sid = await self.b.page()
        node = await self.b.node(sid, a.get("ref"), a.get("selector", ""))
        paths = [str(p) for p in a.get("paths") or []]
        await self.b.call("DOM.setFileInputFiles", {"files": paths, "backendNodeId": node}, sid)
        return _text(f"Set {len(paths)} file(s) on the input.")

    async def _screenshot(self, a: dict) -> list[dict]:
        sid = await self.b.page()
        got = await self.b.call("Page.captureScreenshot", {
            "format": "png", **({"captureBeyondViewport": True} if a.get("full_page") else {})},
            sid, timeout=60)
        return [{"type": "image", "data": got["data"], "mimeType": "image/png"}]

    async def _tabs(self, a: dict) -> list[dict]:
        act = a.get("action") or "list"
        tabs = await self.b.tabs()
        i = a.get("index")
        if act == "new":
            self.b.current = (await self.b.call("Target.createTarget",
                                                {"url": "about:blank"}))["targetId"]
            if a.get("url"):
                return await self._navigate({"url": a["url"]})
        elif act in ("select", "close"):
            if not isinstance(i, int) or not 0 <= i < len(tabs):
                raise CdpError(f"no tab {i}: there are {len(tabs)}")
            if act == "select":
                self.b.current = tabs[i]["targetId"]
            else:
                await self.b.call("Target.closeTarget", {"targetId": tabs[i]["targetId"]})
        tabs = await self.b.tabs()
        if self.b.current not in [t["targetId"] for t in tabs] and tabs:
            self.b.current = tabs[0]["targetId"]
        return _text("\n".join(f"{n}{' (current)' if t['targetId'] == self.b.current else ''}: "
                               f"{t.get('title') or ''} {t.get('url')}"
                               for n, t in enumerate(tabs)) or "No tabs.")

    async def _wait(self, a: dict) -> list[dict]:
        most = max(0.0, min(30.0, float(a.get("seconds") or (30 if a.get("text") else 2))))
        want = str(a.get("text") or "")
        end = time.monotonic() + most
        sid = await self.b.page()
        while want and time.monotonic() < end:
            got = (await self.b.evaluate(sid, "document.body ? document.body.innerText : ''")
                   ).get("value") or ""
            if want in got:
                return _text(f"The page shows {want!r}.")
            await asyncio.sleep(0.5)
        if not want:
            await asyncio.sleep(most)
            return _text(f"Waited {most:g} s.")
        return _text(f"After {most:g} s the page does not show {want!r}.")

    async def _dialog(self, a: dict) -> list[dict]:
        d = self.b.dialog
        if d is None:
            return _text("No dialog is open.")
        await self.b.call("Page.handleJavaScriptDialog", {
            "accept": bool(a["accept"]), **({"promptText": str(a["prompt_text"])}
                                            if a.get("prompt_text") is not None else {})},
            d["session"])
        self.b.dialog = None
        return _text(f"Answered the {d['type']} ({d['message']!r}).")

    async def _handover(self, a: dict) -> list[dict]:
        if not self.view.active:
            async with self.b._lock:
                if a.get("url"):
                    await self._navigate({"url": a["url"]})
                await self.view.start(str(a.get("reason") or "The agent hands you the browser."))
            said = (f"The live view is open: ask the person to open this run's live preview "
                    f"(port {VIEW_PORT}) from the run's page, do what you asked there and "
                    "press Done. ")
        else:
            said = ""
        wait = max(0.0, min(float(WAIT_MOST), float(a.get("wait_s") or WAIT_MOST)))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.view.done.wait(), wait)
        if self.view.done.is_set():
            why = self.view.ended_why
            sid = await self.b.page()
            return _text((f"The view ended: {why}. " if why else "The person pressed Done. ")
                         + "The browser is yours again, on " + await self.b.where(sid))
        return _text(said + "They have not pressed Done yet: call browser_handover again to "
                     "go on waiting.")


def _text(s: str) -> list[dict]:
    return [{"type": "text", "text": s}]


# ------------------------------------------------------------------ MCP over stdio

async def serve(server: Server, reader, write) -> None:
    async def answer(msg: dict) -> None:
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:
            return
        try:
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion") or PROTOCOL,
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "haskap-browser", "version": "1.0.0"}}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                name, args = params.get("name"), params.get("arguments") or {}
                if name not in {t["name"] for t in TOOLS}:
                    raise KeyError(f"no tool {name}")
                try:
                    result = {"content": await server.tool(name, args)}
                except (CdpError, KeyError, ValueError, TypeError,
                        TimeoutError) as exc:
                    result = {"content": _text(f"{type(exc).__name__ if not str(exc) else exc}"),
                              "isError": True}
            elif method == "ping":
                result = {}
            else:
                return write({"jsonrpc": "2.0", "id": mid, "error": {
                    "code": -32601, "message": f"no method {method}"}})
            write({"jsonrpc": "2.0", "id": mid, "result": result})
        except Exception as exc:  # noqa: BLE001 - answered, the server goes on
            write({"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(exc)}})

    tasks = set()
    while True:
        line = await reader.readline()
        if not line:
            break
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict):
            t = asyncio.get_running_loop().create_task(answer(msg))
            tasks.add(t)
            t.add_done_callback(tasks.discard)
    for t in list(tasks):
        with contextlib.suppress(Exception):
            await t


async def main() -> int:
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=1 << 24)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    out = sys.stdout

    def write(doc: dict) -> None:
        out.write(json.dumps(doc, ensure_ascii=False) + "\n")
        out.flush()

    await serve(Server(), reader, write)
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
