# adapters/browser_use_adapter/person_chrome.py
# Purpose: browser-use in the Chrome the person has open, for a task with a "browser: chrome" line
#   (upstream's Browser('chrome'), "the Chrome you have open, with your logins"): a relay on this
#   computer between the run's jail and that Chrome. The jail never reaches Chrome itself: it
#   speaks to this relay's socket, in the run's sealed folder of senders, and each of its DevTools
#   commands is judged here (rule):
#   * one that only looks goes on. JavaScript is first run in V8's own way to look without
#     changing (throwOnSideEffect), which stops before the first change; only what it stops is
#     a change;
#   * one that changes something (opens an address, clicks, types, runs such JavaScript, gives a
#     page a file, closes a tab of the person's, or is not known here) is asked first, with what it
#     is, unless the person's approval mode is Full auto or they allowed that site for the run;
#   * a login, a payment or a purchase, and reading the browser's cookies, which are the person's
#     sign-ins, are asked in every mode, as in Haskap's own browser (browser_guard.js and the
#     check of each request, harness.runtime.browser_relay);
#   * one that reaches past the pages (closing the browser, its settings and extensions, files of
#     this computer, its download folder) is refused, and such pages are not shown to it.
#   Chrome opens that way only once the person turned it on there (chrome://inspect/#remote-debugging,
#   Chrome 144 or newer), and asks them itself, in every mode, before each new connection: this relay
#   makes one a run. Every new window, and each request of a page opened since, passes the relay before it goes on, as
#   Chrome tells of some too late otherwise (a window's first requests, a frame in a sandbox, what a page sends while it
#   is left): what is none of browser-use's doing goes on at once, and is neither kept nor asked about.
#   An answer can take the person longer than browser-use waits for a command. So a command that is
#   asked about is answered at once with the word ASKS and a ticket, and the question is asked once
#   its REPL's side (shim/haskap_browser_use_chrome.py) comes back with that ticket, which it does
#   until the answer is there ("Haskap.answer").
# Used by: adapters/browser_use_adapter/sender.py, tests/entries/test_browser_use_own_chrome.py.

from __future__ import annotations

import base64
import contextlib
import copy
import json
import os
import queue
import re
import secrets
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from adapters._shared.shown_address import UNSEEN, site, spelled

RECORD = "own-chrome.jsonl"
SOCKET = "own-chrome.sock"
# What a command that is asked about is answered with, before its ticket.
ASKS = "haskap-asks:"
# How long one "Haskap.answer" waits for the person before it says that there is no answer yet.
POLL_S = 2.0
# How long Chrome may take for one command of the relay's own, and the person for Chrome's own question.
CALL_S, COMMAND_S = 30.0, 120.0
ALLOW_S = 600.0
# How long one yes to a login, a payment or a purchase lets that action's own requests through.
APPROVED_FOR_S = 30.0
MAX_MESSAGE = 128 * 1024 * 1024
# The most of a command one question shows (harness.entries.ask_person.MAX_QUESTION, less its words).
SHOWN = 3000
WORLD, BINDING = "haskap-guard", "__haskapGuard"

# How long the page's guard holds anything without a word from the relay (which gives one every BEAT_S): when
# the relay is gone, the page is the person's alone again.
ALONE_S, BEAT_S = 60, 15.0
# Where browsers of Chrome's kind keep what they know on Linux (browser-harness's daemon.py, in its
# order): in it a browser whose debugging the person turned on names its port and its address.
PROFILES = (".config/google-chrome", ".config/chromium", ".config/chromium-browser",
         ".config/microsoft-edge", ".config/microsoft-edge-beta", ".config/microsoft-edge-dev",
         ".var/app/org.chromium.Chromium/config/chromium",
         ".var/app/com.google.Chrome/config/google-chrome",
         ".var/app/com.brave.Browser/config/BraveSoftware/Brave-Browser",
         ".var/app/com.microsoft.Edge/config/microsoft-edge")
_ENDPOINT = re.compile(r"/devtools/browser/[0-9A-Za-z-]{1,80}")

# ---- what each command is

LOOKS = frozenset({
    "Browser.getVersion", "Browser.getWindowForTarget", "Browser.getWindowBounds",
    "Target.getTargets", "Target.getTargetInfo", "Target.setDiscoverTargets",
    "Target.detachFromTarget", "Target.activateTarget",
    "Page.enable", "Page.disable", "Page.getFrameTree", "Page.getLayoutMetrics",
    "Page.captureScreenshot", "Page.printToPDF", "Page.getNavigationHistory", "Page.bringToFront",
    "Page.createIsolatedWorld", "Page.setLifecycleEventsEnabled", "Page.getResourceTree",
    "Page.getResourceContent", "Page.searchInResource", "Page.captureSnapshot",
    "Page.startScreencast", "Page.stopScreencast", "Page.screencastFrameAck", "Page.stopLoading",
    "Runtime.enable", "Runtime.disable", "Runtime.releaseObject", "Runtime.releaseObjectGroup",
    "Runtime.getProperties", "Runtime.runIfWaitingForDebugger",
    "Runtime.globalLexicalScopeNames", "Runtime.discardConsoleEntries",
    "DOM.enable", "DOM.disable", "DOM.focus", "DOM.getDocument", "DOM.getFlattenedDocument", "DOM.describeNode",
    "DOM.resolveNode", "DOM.requestNode", "DOM.requestChildNodes", "DOM.querySelector",
    "DOM.querySelectorAll", "DOM.getBoxModel", "DOM.getContentQuads", "DOM.getNodeForLocation",
    "DOM.getAttributes", "DOM.getOuterHTML", "DOM.getFrameOwner", "DOM.performSearch",
    "DOM.getSearchResults", "DOM.discardSearchResults", "DOM.scrollIntoViewIfNeeded",
    "DOM.pushNodesByBackendIdsToFrontend", "DOM.pushNodeByPathToFrontend",
    "DOM.getNodesForSubtreeByStyle", "DOM.collectClassNamesFromSubtree",
    "DOMSnapshot.enable", "DOMSnapshot.disable", "DOMSnapshot.captureSnapshot",
    "DOMDebugger.getEventListeners",
    "Accessibility.enable", "Accessibility.disable", "Accessibility.getFullAXTree",
    "Accessibility.getPartialAXTree", "Accessibility.getRootAXNode",
    "Accessibility.getChildAXNodes", "Accessibility.getAXNodeAndAncestors",
    "Accessibility.queryAXTree",
    "CSS.enable", "CSS.disable", "CSS.getComputedStyleForNode", "CSS.getMatchedStylesForNode",
    "CSS.getInlineStylesForNode", "CSS.getStyleSheetText", "CSS.getPlatformFontsForNode",
    "Network.enable", "Network.disable", "Network.getResponseBody", "Network.getRequestPostData",
    "Network.searchInResponseBody", "Log.enable", "Log.disable", "Log.clear",
    "Performance.enable", "Performance.disable", "Performance.getMetrics",
    "Overlay.enable", "Overlay.disable", "Overlay.hideHighlight", "Overlay.highlightNode",
    "Overlay.highlightRect", "Overlay.highlightQuad",
    "Emulation.setEmulatedMedia", "Emulation.setDeviceMetricsOverride",
    "Emulation.clearDeviceMetricsOverride", "Emulation.setFocusEmulationEnabled",
    "Emulation.setDefaultBackgroundColorOverride",
    "IO.read", "IO.close", "Schema.getDomains"})
# Those of them a page can answer with something of its own.
_STIRS = frozenset({"Target.createTarget", "Input.dispatchKeyEvent", "Input.dispatchMouseEvent", "DOM.focus"})
# The browser's cookies: whoever has them is signed in as the person, anywhere; changed or cleared, the
# person is signed in as another, or nowhere.
SIGN_INS = frozenset({"Network.getCookies", "Network.getAllCookies", "Storage.getCookies",
                      "Page.getCookies"})
CHANGED_SIGN_INS = frozenset({
    "Network.setCookie", "Network.setCookies", "Network.deleteCookies", "Network.clearBrowserCookies",
    "Storage.setCookies", "Storage.clearCookies", "Storage.clearDataForOrigin",
    "Storage.clearDataForStorageKey", "Page.deleteCookie"})
# What a site may do from then on (its camera, its microphone, the place it is at).
PERMISSIONS = frozenset({"Browser.setPermission", "Browser.grantPermissions", "Browser.resetPermissions"})
NOT_HERE = "Haskap does not let a run do that in the person's own browser"
OWN_CHECK = "Haskap checks the browser's requests itself"
FLAT = "attach with flatten: true"
REFUSED = {
    "Target.exposeDevToolsProtocol": NOT_HERE, "Target.setRemoteLocations": NOT_HERE,
    "Target.sendMessageToTarget": FLAT, "Target.autoAttachRelated": FLAT,
    "Target.openDevTools": NOT_HERE, "Target.createBrowserContext":
    "the person's own browser is used as it is: open a tab in it",
    "Target.disposeBrowserContext": NOT_HERE, "Target.getBrowserContexts": NOT_HERE,
    "Browser.close": "the person closes their browser", "Browser.crash": NOT_HERE,
    "Browser.crashGpuProcess": NOT_HERE, "Browser.executeBrowserCommand": NOT_HERE,
    "Browser.getBrowserCommandLine": NOT_HERE, "Page.crash": NOT_HERE,
    "Browser.setDownloadBehavior": "downloads go to the person's own download folder, as always",
    "Page.setDownloadBehavior": "downloads go to the person's own download folder, as always",
    "Security.setIgnoreCertificateErrors": "certificate errors are never ignored",
    "Security.setOverrideCertificateErrors": "certificate errors are never ignored",
    "Security.handleCertificateError": "certificate errors are never ignored",
    "Network.setRequestInterception": OWN_CHECK, "Network.continueInterceptedRequest": OWN_CHECK,
    "Network.loadNetworkResource": "open the address as a page",
    "Emulation.setScriptExecutionDisabled": "Haskap's own check of each page is a script in it",
    # (The page's guard goes by the page's clock.)
    "Emulation.setVirtualTimePolicy": NOT_HERE,
    "Page.setBypassCSP": NOT_HERE}
# Whole parts of Chrome that are no page's: its settings, extensions, saved passwords and cards,
# security keys, apps, the computer and the network it is on.
REFUSED_PARTS = frozenset({"Fetch", "Extensions", "Autofill", "WebAuthn", "FedCm", "PWA", "Tethering",
                           "SystemInfo", "Tracing", "BluetoothEmulation", "DeviceAccess", "Cast",
                           "Memory", "HeapProfiler", "Debugger", "FileSystem", "SmartCardEmulation"})
# What its JavaScript may be given to be tried without changing anything.
_TRIED = {"Runtime.evaluate": frozenset({"expression", "objectGroup", "silent", "contextId",
                                         "uniqueContextId", "returnByValue", "timeout",
                                         "awaitPromise", "userGesture", "replMode",
                                         "disableBreaks"}),
          "Runtime.callFunctionOn": frozenset({"functionDeclaration", "objectId", "arguments",
                                               "silent", "returnByValue", "userGesture",
                                               "awaitPromise", "executionContextId",
                                               "uniqueContextId", "objectGroup"})}
# The numbers JSON has no way to write. (V8 reads such an argument as code, before the call.)
_NUMBER = re.compile(r"-?[0-9]{1,1000}n|NaN|-?Infinity|-0")
# A value as JSON, as V8 hands one over by value (a date or a function as an empty object): what is handed over is read
# after the look is over, when a getter in it would run as any code of the page's.
_COPY = """function () { return JSON.stringify(this, function (k, v) {
 return typeof this[k] === 'function' ? {} : this[k]; }); }"""
_SIDE_EFFECT = "EvalError: Possible side-effect in debug-evaluate"
_OBJECT = re.compile(r"-?\d+\.(\d+)\.\d+")
# A page's own cookies, which are the person's sign-in to it where its site lets scripts read them: reading them is made
# a change to V8's way to look (it writes to a thing that was there before). To the page it is as before. V8 does not say
# what stopped a look: tried again in a world of the relay's own (TELLS), reading them fails by this name.
_COOKIES = """(() => { const at = Object.getOwnPropertyDescriptor(Document.prototype, 'cookie'), seen = {n: 0};
 if (!at || !at.configurable || !at.get || at.get.name === 'haskapCookies') return 0;
 Object.defineProperty(Document.prototype, 'cookie', {...at, get: function haskapCookies() {
  seen.n = 1; return at.get.call(this); }}); return 0; })()"""
TELLS, _NAMED = "haskap-tells", "haskapCookies: read"
_TELLS = f"""Object.defineProperty(Document.prototype, 'cookie', {{get() {{ throw new Error('{_NAMED}'); }}}}); 0"""
# What stands at a point of a page or has its keys, told in the relay's own world of it.
_AT = """(x, y) => { const e = x === null ? document.activeElement : document.elementFromPoint(x, y);
 if (!e || e === document.body && x === null) return ''; const own = e.closest('button,a,input,select,textarea,label,[role],[onclick]') || e;
 const a = (n) => own.getAttribute(n) || ''; const said = own.type === 'password' ? '' :
 (own.innerText || (own.type === 'submit' || own.type === 'button' ? own.value : '') || '');
 return JSON.stringify({tag: e.tagName, edits: e.isContentEditable || e.tagName === 'TEXTAREA' ||
  e.tagName === 'INPUT' && !/^(button|submit|reset|image|checkbox|radio|file|color|range|hidden)$/.test(e.type),
 secret: e.type === 'password', n: Array.prototype.indexOf.call(document.getElementsByTagName(e.tagName), e), kind: own.tagName + (own.type ? ' ' + own.type : ''),
 says: [a('aria-label'), said, a('placeholder'), a('title'), a('name')].map((t) => t.trim()).find((t) => t) || '',
 to: own.href ? String(own.href) : own.form && own.form.action ? String(own.form.action) : '',
 src: e.tagName === 'IFRAME' || e.tagName === 'FRAME' ? String(e.src) : ''}); }"""


# Returns: ``text`` as a question shows it: one line of it, no unseen characters, the curly quotes it
#   is shown in not its to end, at most ``most``.
def plain(text, most: int = 200) -> str:
    said = UNSEEN.sub("", " ".join(str(text or "").split())).replace("“", '"').replace("”", '"')
    return said if len(said) <= most else said[:most - 1] + "…"


def _origin(url: str) -> str:
    u = urlsplit(url)
    with contextlib.suppress(ValueError):
        return f"{u.scheme}://{(u.hostname or '').lower()}:{u.port or (443 if u.scheme == 'https' else 80)}"
    return ""


# Returns: Whether browser-use may know of ``info``, a target of Chrome's: a page or a frame of the web's.
def shown(info: dict) -> bool:
    return info.get("type") in ("page", "iframe") and str(info.get("url") or "about:blank").startswith(
        ("http://", "https://", "about:blank", "about:srcdoc"))


# Returns: (the address of the open browser whose debugging the person turned on, its folder's name), or
#   None when there is none.
def endpoint() -> tuple[str, str] | None:
    for base in (Path.home() / p for p in PROFILES):
        at = base / "DevToolsActivePort"
        try:
            fd = os.open(at, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "r", encoding="ascii") as f:
                port, path = f.read(200).splitlines()[:2]
            if not 0 < int(port) < 65536 or not _ENDPOINT.fullmatch(path):
                continue
            socket.create_connection(("127.0.0.1", int(port)), timeout=0.5).close()
        except (OSError, ValueError):
            continue
        return f"ws://127.0.0.1:{int(port)}{path}", base.name
    return None


class Gone(RuntimeError):
    pass


# What one command waits for the person with: what is asked, and what is done on their yes.
class _Ticket:

    def __init__(self, run: Callable[[], dict]) -> None:
        self.run, self.done, self.answer = run, threading.Event(), {}
        self.begun = False


# The requests looked at before they are sent.
PATTERNS = {"patterns": [{"urlPattern": "*", "resourceType": kind, "requestStage": "Request"}
                         for kind in ("Document", "XHR", "Fetch", "Ping", "Other")]}


# Every new window, and every worker that pages share, held until the relay lets it go.
HOLD = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}
SHARED = ("shared_worker", "service_worker")
KINDS = {"filter": [*({"type": kind} for kind in ("page", *SHARED)), {"exclude": True}]}
# How long after the person opened another address in a tab it is theirs again.
LEFT_S = 2.0
# How Chrome says that the person themselves opened an address.
BY_PERSON = frozenset({"typed", "address_bar", "auto_bookmark", "generated", "keyword", "keyword_generated"})
# How long a request that one look let through is not asked about at the next one's, and how long it is looked for
# whose a frame is.
LET_S, WHOSE_S = 5.0, 2.0
# The most that waits for one connection of the run's to read it, and how many of its commands are done at once (the
# next are read once one of these ended): the person's own pages wait for the same relay.
UNREAD = 512 * 1024 * 1024
AT_ONCE = 256


# The relay of one run.
#   ``ask``: (question, choices) -> the person's answer, as harness.entries.ask_person gives it;
#   ``mode``: the approval mode in force now; ``keep``: adds a row to the run's record of what was
#   asked and decided; ``record``: to the run's record of its browser (browser.jsonl); ``upload``: a
#   copy of a file of the run's for a page, where the jail cannot change it meanwhile (ValueError for
#   any other file); ``pages``: how many more the run may open; ``hide``: a text without the secret
#   values the person gave the run; ``harmless``: code of browser-use's own that changes nothing of a page's
#   but its own marks, and the name it has there.
class Relay:

    def __init__(self, ws, *, ask, mode, keep, record, upload, guard: str, pages: int = 20,
                 local: bool = False, harmless: dict[str, str] | None = None,
                 hide: Callable[[str], str] = str) -> None:
        self.called = frozenset(f"({code})()" for code in harmless or () if code.startswith("()"))
        self.ws, self.ask, self.mode, self.keep, self.record = ws, ask, mode, keep, record
        self.upload, self.local, self.harmless, self.hide = upload, local, harmless or {}, hide
        self.guard = f"globalThis.__haskapGuardUntil = Date.now() + {ALONE_S}000;\n{guard}"
        self.pages, self.opened = pages, 0
        self.lock, self.watching = threading.Lock(), threading.RLock()
        self.sending, self.asking = threading.Lock(), threading.Lock()
        self.last = 0
        self.waits: dict[int, Callable[[dict], None]] = {}
        self.targets: dict[str, dict] = {}
        # The relay's own session on each page and frame browser-use is attached to (by target), and back.
        self.own: dict[str, str] = {}
        self.owned: dict[str, str] = {}
        # The page each frame and worker is of; the guard's worlds of each of its sessions; and the
        # worlds known of each page or frame ({its number or unique id: whether it is the guard's}).
        self.page_of: dict[str, str] = {}
        # The page or frame with a session that each frame seen is in; the sites that browser-use's pages had open;
        # each worker that pages share, by its site; the windows held, by target; the requests let through (the
        # looks they passed, until when).
        self.frames: dict[str, str] = {}
        self.origins: dict[str, set[str]] = {}
        self.reached: set[str] = set()
        self.workers: dict[str, str] = {}
        self.holding: dict[str, str] = {}
        self.let: dict[tuple, tuple[float, set[str]]] = {}
        self.worlds: dict[str, set[int]] = {}
        self.known: dict[str, dict[int | str, bool]] = {}
        self.unique: dict[str, dict[int, str]] = {}
        # The worlds of pages in which reading the page's cookies is no mere look (_COOKIES): (page, number).
        self.fenced: set[tuple[str, int]] = set()
        # The world of TELLS in the main frame of each page.
        self.tells: dict[str, int] = {}
        # The address each page had when browser-use came to it, which stays open to it.
        self.came: dict[str, str] = {}
        # The pages it did something in or opened from one of those: what one does is its doing from then on, also once
        # it moved on by itself. For each of them the places in its history that were there already; and the windows that
        # can reach into each other, each with the first of them.
        self.worked: set[str] = set()
        self.seen: dict[str, set[int]] = {}
        self.group: dict[str, str] = {}
        # The tabs browser-use opened itself, and the sites the person allowed for the run.
        self.tabs: set[str] = set()
        self.sites: set[str] = set()
        self.passes: dict[tuple[str, str], float] = {}
        # Where the mouse is held down in each page, and whether what it holds is dragged.
        self.pressed: dict[str, tuple[float, float, bool]] = {}
        self.typing: dict[str, tuple] = {}
        # What browser-use drew in a page (the object it was told of it by), the fields it gives files it made
        # itself (the object the relay looked each up as), and the sizes of the pieces
        # of each file it made itself and is handing to a page ({(page, its key): {file: {piece: size}}}).
        self.marks: set[str] = set()
        self.inputs: set[str] = set()
        self.pieces: dict[tuple[str, str], dict[int, dict[int, int]]] = {}
        self.tickets: dict[str, _Ticket] = {}
        self.clients: dict[int, _Client] = {}
        self.closed, self.starting = threading.Event(), True
        threading.Thread(target=self._read, daemon=True, name="own-chrome").start()
        self.version = self.call("Browser.getVersion")
        self.call("Target.setDiscoverTargets", {"discover": True})
        # (Before any page's own: a page's look at its requests, once begun, then has this one behind it.)
        self.call("Fetch.enable", PATTERNS)
        self.call("Target.setAutoAttach", {**HOLD, **KINDS})
        self.starting = False
        threading.Thread(target=self._beat, daemon=True, name="own-chrome-beat").start()

    # ---- Chrome's side

    def _write(self, msg: dict) -> None:
        if self.closed.is_set():
            raise Gone("the person's browser is closed")
        with self.sending:
            try:
                self.ws.send(json.dumps(msg))
            except Exception as exc:
                raise Gone("the person's browser is closed") from exc

    # Sends one command, its whole answer given to ``then`` by the reader.
    def send(self, method: str, params: dict | None, session: str, then) -> None:
        with self.lock:
            self.last += 1
            n = self.last
            self.waits[n] = then
        try:
            self._write({"id": n, "method": method, "params": params or {},
                         **({"sessionId": session} if session else {})})
        except Gone:
            self.waits.pop(n, None)
            raise

    # Sends one command. Returns: What waits for its whole answer ({"result"} or {"error"}; never from the reader).
    def begun(self, method: str, params: dict | None = None, session: str = "") -> Callable[[float], dict]:
        done, box = threading.Event(), {}

        def then(msg: dict) -> None:
            box.update(msg)
            done.set()

        def answer(wait: float = CALL_S) -> dict:
            if not done.wait(wait):
                raise Gone(f"the browser did not answer {method}")
            return box

        self.send(method, params, session, then)
        return answer

    # Returns: The whole answer to one command (never from the reader).
    def told(self, method: str, params: dict | None = None, session: str = "",
             wait: float = CALL_S) -> dict:
        return self.begun(method, params, session)(wait)

    # Sends one command that nothing waits for.
    def tell(self, method: str, params: dict | None = None, session: str = "") -> None:
        self.send(method, params, session, lambda _got: None)

    # Returns: The result of one command of the relay's own. Errors: Gone for a refused one.
    def call(self, method: str, params: dict | None = None, session: str = "") -> dict:
        return _result(method, self.told(method, params, session))

    def _read(self) -> None:
        try:
            for raw in self.ws:
                with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError, Gone):
                    msg = json.loads(raw)
                    if "id" in msg:
                        then = self.waits.pop(msg["id"], None)
                        if then is not None:
                            then(msg)
                    else:
                        self._event(msg)
        except Exception:  # noqa: BLE001, S110 - the browser closed, or the connection ended
            pass
        self.close()

    # Ends the relay: every connection of the run's, and the one to Chrome, which takes every session
    #   and everything the relay put in a page's way with it.
    def close(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        with contextlib.suppress(Exception):
            self.ws.close()
        for then in list(self.waits.values()):
            then({"error": {"code": -32000, "message": "the person's browser is closed"}})
        for t in list(self.tickets.values()):
            t.done.set()
        for c in list(self.clients.values()):
            c.close()

    def _event(self, msg: dict) -> None:
        sid, method, p = msg.get("sessionId") or "", msg.get("method") or "", msg.get("params") or {}
        if sid == "":
            if method in ("Target.targetCreated", "Target.targetInfoChanged"):
                info = p["targetInfo"]
                self.targets[info["targetId"]] = info
                if info.get("type") in SHARED:
                    at = str(info.get("url") or "").removeprefix("blob:")
                    # ("": of no site that is told.)
                    self.workers[info["targetId"]] = _origin(at) if at.startswith(("http", "chrome")) else ""
                # (A window of a page it drives is that page's doing too, from before it is looked at.)
                opener = info.get("openerId") or ""
                if method == "Target.targetCreated" and info.get("type") == "page" and opener:
                    if info.get("canAccessOpener"):
                        self.group[info["targetId"]] = self.group.get(opener, opener)
                    if self.drives(opener) or any(self.drives(t) for t in self._reaches(info["targetId"])):
                        self.worked.add(info["targetId"])
                elif info.get("type") == "iframe" and info["targetId"] not in self.page_of and (
                        inside := self._in(str(info.get("parentFrameId") or info.get("parentId") or ""))):
                    self.page_of[info["targetId"]] = self.page_of.get(inside, inside)
            elif method == "Target.targetDestroyed":
                self.targets.pop(p["targetId"], None)
                self.holding.pop(p["targetId"], None)
                self.owned.pop(self.own.pop(p["targetId"], ""), None)
            elif method == "Target.attachedToTarget":
                self._new(p["targetInfo"], p["sessionId"], p.get("waitingForDebugger") is True)
            elif method == "Target.detachedFromTarget":
                self.own.pop(self.owned.pop(p["sessionId"], ""), None)
            elif method == "Fetch.requestPaused":
                whose = self._in(p.get("frameId") or "")
                if whose and not self.drives(whose):
                    self.tell("Fetch.continueRequest", {"requestId": p["requestId"]})
                else:
                    threading.Thread(target=self._last_look, args=(p,), daemon=True).start()
            return
        if sid in self.owned:
            # (What takes the browser's answers, or the person, is done beside the reader.)
            threading.Thread(target=self._own_event, args=(sid, method, p), daemon=True).start() \
                if method in ("Fetch.requestPaused", "Runtime.bindingCalled", "Target.attachedToTarget") \
                else self._own_event(sid, method, p)
            return
        for c in list(self.clients.values()):
            # (Nothing of what is no page of the web's, where the person went on in that tab.)
            if sid in c.sessions and (method == "Target.detachedFromTarget" or shown(
                    self.targets.get(c.sessions[sid]) or {"type": "page"})) and (
                    method != "Page.frameNavigated" or shown({"type": "page", **p["frame"]})):
                c.event(sid, method, p, msg)

    # ---- the relay's own look at the pages browser-use is attached to

    # Gives the relay a session of its own on page or frame ``target`` before browser-use has one:
    #   what holds a login, a payment or a purchase there is in its way from then on.
    # Errors: Gone when it cannot be had.
    def watch(self, target: str) -> None:
        with self.watching:
            if target in self.own:
                return
            held = self.holding.pop(target, "")
            self._watched(held or self.call("Target.attachToTarget", {
                "targetId": target, "flatten": True})["sessionId"], target, held=bool(held))

    # A window or shared worker Chrome holds for session ``sid`` of the relay's (or, at the start, one that is open already):
    #   one a page of browser-use's opened waits until it is watched, any other goes on at once. (By the reader:
    #   nothing here waits.)
    def _new(self, info: dict, sid: str, waits: bool) -> None:
        target = info["targetId"]
        if info.get("type") in SHARED and str(info.get("url") or "").startswith(("http", "blob:http", "data:")):
            self.owned[sid] = target
            self.tell("Fetch.enable", PATTERNS, sid)
            self.tell("Target.setAutoAttach", HOLD, sid)
            self.tell("Runtime.runIfWaitingForDebugger", {}, sid)
        elif not waits and not self.starting:
            # (A session that was asked for.)
            return
        elif info.get("type") == "page" and target in self.worked and target not in self.own:
            self.holding[target] = sid
            threading.Thread(target=self._watch_window, args=(target,), daemon=True).start()
        else:
            self.tell("Runtime.runIfWaitingForDebugger", {}, sid)
            self.tell("Target.detachFromTarget", {"sessionId": sid})

    def _watch_window(self, target: str) -> None:
        try:
            self.watch(target)
        except Gone:
            # (One that cannot be watched is not left open.)
            with contextlib.suppress(Gone):
                self.tell("Target.closeTarget", {"targetId": target})
            return
        # (What it has in its history by now is no place the person opened.)
        with contextlib.suppress(Gone, KeyError):
            there = {e["id"] for e in self._history(self.own[target])["entries"]}
            self.seen.setdefault(target, set()).update(there)

    # Sets up session ``sid`` on ``target``. ``held``: Chrome holds it, and some of it answers only once it is let go: it
    #   is, as soon as its requests are looked at.
    def _watched(self, sid: str, target: str, *, held: bool = False) -> None:
        self.worlds.setdefault(sid, set())
        self.owned[sid], self.own[target] = target, sid
        self.came.setdefault(target, str((self.targets.get(target) or {}).get("url") or ""))
        steps = [
            ("Fetch.enable", PATTERNS), ("Target.setAutoAttach", HOLD),
            ("Runtime.addBinding", {"name": BINDING, "executionContextName": WORLD}),
            ("Runtime.enable", {}), ("Page.enable", {}),
            ("Page.addScriptToEvaluateOnNewDocument",
             {"source": self.guard, "worldName": WORLD, "runImmediately": True}),
            ("Page.addScriptToEvaluateOnNewDocument", {"source": _COOKIES, "runImmediately": True}),
            ("Page.addScriptToEvaluateOnNewDocument",
             {"source": _TELLS, "worldName": TELLS, "runImmediately": True}),
            # (browser-use works in tabs behind the one the person looks at, where Chrome draws nothing and
            # never answers a turn of the wheel: to the page it has the focus while the relay is there.)
            *([("Emulation.setFocusEmulationEnabled", {"enabled": True})]
              if (self.targets.get(target) or {}).get("type") == "page" else [])]
        try:
            begun = [(m, self.begun(m, p, sid)) for m, p in steps]
            tree = self.begun("Page.getFrameTree", {}, sid)
            for n, (method, answer) in enumerate(begun):
                _result(method, answer())
                if n == 1 and held:
                    self.tell("Runtime.runIfWaitingForDebugger", {}, sid)
            self._frames_of(target, tree().get("result") or {})
        except Gone:
            self.own.pop(target, None)
            self.owned.pop(sid, None)
            raise

    def _own_event(self, sid: str, method: str, p: dict) -> None:
        with contextlib.suppress(Gone, KeyError, ValueError):
            target = self.owned.get(sid, "")
            if method == "Runtime.executionContextCreated":
                c, known = p["context"], self.known.setdefault(target, {})
                own = c.get("name") in (WORLD, TELLS)
                if c.get("name") == TELLS and (c.get("auxData") or {}).get("frameId") == target:
                    self.tells[target] = c["id"]
                known[c["id"]] = own
                if c.get("uniqueId"):
                    known[c["uniqueId"]] = own
                    self.unique.setdefault(target, {})[c["id"]] = c["uniqueId"]
                if c.get("name") == WORLD:
                    self.worlds[sid].add(c["id"])
                elif own:
                    pass
                elif (c.get("auxData") or {}).get("isDefault"):
                    self.fenced.add((target, c["id"]))
                # (A world of an extension of the person's is left as it is: nothing in it is taken for a look.)
                elif "-extension:" not in str(c.get("origin") or ""):
                    self.send("Runtime.evaluate", {"expression": _COOKIES, "contextId": c["id"], "silent": True}, sid,
                              lambda got, at=(target, c["id"]): "result" in got and self.fenced.add(at))
            elif method in ("Runtime.executionContextDestroyed", "Runtime.executionContextsCleared"):
                unique, known = self.unique.get(target, {}), self.known.get(target, {})
                for n in [p["executionContextId"]] if "executionContextId" in p else list(known):
                    self.fenced.discard((target, n))
                    known.pop(unique.pop(n, None), None)
                    known.pop(n, None)
            elif method == "Page.frameAttached":
                self.frames[p["frameId"]] = target
            elif method == "Page.frameNavigated":
                # (A page that Chrome kept as it was wakes up, with all that browser-use set going in it.)
                if p.get("type") == "BackForwardCacheRestore" and target in self.seen and not p["frame"].get("parentId"):
                    self.worked.add(target)
                elif target in self.worked and not p["frame"].get("parentId"):
                    threading.Thread(target=self._moved_on, args=(target, sid, str(p["frame"].get("loaderId"))),
                                     daemon=True).start()
                self._frames_of(target, {"frameTree": {"frame": p["frame"]}})
            elif method == "Target.attachedToTarget":
                self._child(target, p["targetInfo"], p["sessionId"])
            elif method == "Target.detachedFromTarget":
                self.own.pop(self.owned.pop(p["sessionId"], ""), None)
            elif method == "Runtime.bindingCalled" and p.get("name") == BINDING \
                    and p.get("executionContextId") in self.worlds.get(sid, ()):
                self._held_in_page(sid, p)
            elif method == "Fetch.requestPaused":
                self._paused(sid, p)

    # A frame or a worker of page ``target``, waiting for the relay's session ``sid`` on it: held to the
    #   same as its page before it runs.
    def _child(self, target: str, info: dict, sid: str) -> None:
        child = info["targetId"]
        self.page_of[child] = self.page_of.get(target, target)
        try:
            if info.get("type") == "iframe" and child not in self.own:
                self.targets.setdefault(child, info)
                self._watched(sid, child)
            elif info.get("type") != "iframe":
                self.owned[sid] = child
                self.told("Fetch.enable", PATTERNS, sid)
                # (The workers it starts itself.)
                self.told("Target.setAutoAttach", HOLD, sid)
        finally:
            self.told("Runtime.runIfWaitingForDebugger", {}, sid)

    # Page ``target`` of the person's, which browser-use did something in, shows document ``loader`` now: the page is the
    #   person's alone again when they opened it themselves, typed or from a bookmark, at a place in its history that was
    #   not there before. (Neither can a page make its own doing look so, nor browser-use: _change.) Not while another
    #   window that can reach into it is one browser-use did something in.
    def _moved_on(self, target: str, sid: str, loader: str) -> None:
        with contextlib.suppress(Gone, KeyError, IndexError):
            got = self._history(sid)
            now, known = got["entries"][got["currentIndex"]], target in self.seen
            seen = self.seen.setdefault(target, set())
            shows = self._shows(sid) == loader
            new = known and now["id"] not in seen
            seen.update(e["id"] for e in got["entries"] if shows or e is not now)
            if not shows or not new or now.get("transitionType") not in BY_PERSON:
                return
            # (What the page before sent while it was left is not the person's yet.)
            self.closed.wait(LEFT_S)
            if self._shows(sid) == loader and not any(self.drives(t) and t in self.targets for t in self._reaches(target)):
                self.worked.discard(target)

    # Returns: The history of the page of session ``sid`` (Page.getNavigationHistory's answer), which Chrome does not tell
    #   in the moment it changes from one page to the next. Errors: Gone when it does not tell it after that either.
    def _history(self, sid: str) -> dict:
        for _ in range(20):
            with contextlib.suppress(Gone):
                return self.call("Page.getNavigationHistory", {}, sid)
            if self.closed.wait(0.1):
                break
        return self.call("Page.getNavigationHistory", {}, sid)

    # Returns: The document that the page of session ``sid`` shows.
    def _shows(self, sid: str) -> str:
        return str(self.call("Page.getFrameTree", {}, sid)["frameTree"]["frame"].get("loaderId"))

    # Returns: The other windows that page ``target`` can reach into, or that can reach into it.
    def _reaches(self, target: str) -> list[str]:
        first = self.group.get(target, target)
        return [t for t in {first, *self.group} if t != target and self.group.get(t, t) == first]

    # Counts page ``target`` as one browser-use does something in, and the windows that its code can reach from there.
    def _works(self, target: str) -> None:
        if target in self.worked:
            return
        # (Without it, no place the person opens there is taken for a new one: _moved_on.)
        with contextlib.suppress(KeyError, Gone):
            there = {e["id"] for e in self._history(self.own[target])["entries"]}
            self.seen.setdefault(target, set()).update(there)
        self.worked.add(target)
        for other in self._reaches(target):
            if other in self.targets and other not in self.worked:
                with contextlib.suppress(Gone):
                    self.watch(other)
                self._works(other)

    # Notes the frames of ``target`` in ``tree`` (Page.getFrameTree's answer), and their sites.
    def _frames_of(self, target: str, tree: dict) -> None:
        page, left = self.page_of.get(target, target), [tree.get("frameTree") or {}]
        for one in left:
            left += one.get("childFrames") or []
            if frame := one.get("frame"):
                self.frames[frame["id"]] = target
                self.origins.setdefault(page, set()).add(_origin(str(frame.get("url") or "").removeprefix("blob:")))
        if self.drives(page):
            self.reached |= self.origins.get(page, set())

    # Returns: The page, frame or worker that frame ``frame`` is or is in, "" when it is not known.
    def _in(self, frame: str) -> str:
        if frame in self.page_of or frame in self.tabs or frame in self.worked or frame in self.workers \
                or (self.targets.get(frame) or {}).get("type") == "page":
            return frame
        return self.frames.get(frame, "")

    # Returns: As _in, looked for a moment: in the pages browser-use is attached to, then in the others, of which nothing
    #   but the numbers of their frames is asked. "" when it is in none.
    def _whose(self, frame: str) -> str:
        until = time.monotonic() + WHOSE_S
        while not (found := self._in(frame)) and time.monotonic() < until and not self.closed.wait(0.05):
            for target, sid in list(self.own.items()):
                with contextlib.suppress(Gone):
                    self._frames_of(target, self.told("Page.getFrameTree", {}, sid, wait=0.5).get("result") or {})
            for target in [] if self._in(frame) else [t for t, i in list(self.targets.items()) if i.get("type") in (
                    "page", "iframe") and t not in self.own and shown(i)]:
                with contextlib.suppress(Gone, KeyError):
                    sid = self.told("Target.attachToTarget", {"targetId": target, "flatten": True})["result"]["sessionId"]
                    try:
                        tree = self.told("Page.getFrameTree", {}, sid, wait=0.5)
                    finally:
                        self.tell("Target.detachFromTarget", {"sessionId": sid})
                    self._frames_of(target, tree.get("result") or {})
                    if self._in(frame):
                        break
        return found

    # Says to the guard in every page every BEAT_S seconds that the relay is there.
    def _beat(self) -> None:
        while not self.closed.wait(BEAT_S):
            self._say(f"globalThis.__haskapGuardUntil = Date.now() + {ALONE_S}000; 0")

    # Runs ``code`` in every guard's world, without waiting for its answers.
    def _say(self, code: str) -> None:
        for sid, worlds in list(self.worlds.items()):
            for context in list(worlds):
                with contextlib.suppress(Gone):
                    self.send("Runtime.evaluate", {"expression": code, "contextId": context}, sid,
                              lambda got, w=worlds, c=context: "error" in got and w.discard(c))

    # Returns: Whether what page (or frame, or worker) ``target`` opens or sends now can be browser-use's
    #   doing: always in a tab it opened itself, in one of the person's from when it did something there until they open
    #   another address in it.
    def drives(self, target: str) -> bool:
        page = self.page_of.get(target, target)
        if page in self.workers:
            # (Pages share it: whose word it does is not told.)
            return bool(self.reached) and self.workers[page] in {"", *self.reached}
        return page in self.tabs or page in self.worked

    # A login, a payment or a purchase the page's guard holds: asked, then done again or not.
    def _held_in_page(self, sid: str, p: dict) -> None:
        doc, target = json.loads(p["payload"]), self.owned.get(sid, "")
        action, url = doc.get("kind"), self._url(target)
        if action not in ("login", "payment", "purchase"):
            return
        yes = not self.drives(target) or self._real(
            action, url, str(doc.get("what") or ""), str(doc.get("target") or ""))
        if yes:
            self.passes[action, _origin(str(doc.get("target") or "") or url)] = \
                time.monotonic() + APPROVED_FOR_S
        self.told("Runtime.evaluate", {
            "expression": f"__haskapGuardRelease({int(doc['id'])}, {'true' if yes else 'false'})",
            "contextId": p["executionContextId"], "userGesture": True}, sid)

    # A request of a page browser-use is attached to, before it is sent: one that logs in, pays or buys
    #   is asked about, and a page is opened only where Haskap opens any, as many as the run may; the
    #   rest goes on, and so does all the person does themselves.
    def _paused(self, sid: str, p: dict) -> None:
        req, rid = p["request"], p["requestId"]
        target, ok = self.owned.get(sid, ""), False
        try:
            ok = not self.drives(target) or self._may_send(sid, target, p, req)
        finally:
            self.told(*(("Fetch.continueRequest", {"requestId": rid}) if ok else
                        ("Fetch.failRequest", {"requestId": rid, "errorReason": "BlockedByClient"})), sid)

    def _may_send(self, sid: str, target: str, p: dict, req: dict) -> bool:
        from harness.runtime import browser_relay

        url, method = str(req.get("url") or ""), str(req.get("method") or "GET")
        if p.get("resourceType") == "Document":
            self.reached.add(_origin(url.removeprefix("blob:")))
            main = p.get("frameId") == target
            why = "" if _origin(url) == _origin(self.came.get(target, "")) else \
                browser_relay.url_refusal(url, local=self.local)
            if main and not why and not p.get("redirectedRequestId"):
                if self.opened >= self.pages:
                    why = f"the run's page-visit limit is reached ({self.pages} more when it began)"
                else:
                    self.opened += 1
            self.record({"kind": "page" if main else "frame", "url": url[:4000], "where": "own-chrome",
                         **({"status": "refused", "why": why} if why else {"status": "opened"})})
            if why:
                return False
        action = browser_relay.sensitive_request(method, url, _body(req), _header(req, "content-type"))
        return not action or self._let(sid, action, method, url, _body(req), target)

    # Returns: Whether request ``method`` ``url`` with ``body``, a login, a payment or a purchase, may be sent: one that
    #   was let through at another look (``sid``: this one's session) is not asked about again.
    def _let(self, sid: str, action: str, method: str, url: str, body: str, target: str) -> bool:
        key, now = (method, url, body), time.monotonic()
        with self.lock:
            self.let = {k: v for k, v in self.let.items() if v[0] > now}
            if key in self.let and sid not in self.let[key][1]:
                self.let[key][1].add(sid)
                return True
        if now >= self.passes.get((action, _origin(url)), 0.0) \
                and not self._real(action, self._url(target).removeprefix("blob:") or url, f"{method} {url}", url):
            return False
        with self.lock:
            self.let[key] = (time.monotonic() + LET_S, {sid})
        return True

    # The last look at a request, whatever page, frame or worker of the browser's it is of, before it leaves: those of
    #   browser-use's pages that no look of the page's own saw are held to the same.
    def _last_look(self, p: dict) -> None:
        from harness.runtime import browser_relay

        ok = False
        try:
            req, frame = p["request"], str(p.get("frameId") or "")
            url, method, body = str(req.get("url") or ""), str(req.get("method") or "GET"), _body(req)
            action = browser_relay.sensitive_request(method, url, body, _header(req, "content-type"))
            why = browser_relay.url_refusal(url, local=self.local) if p.get("resourceType") == "Document" else ""
            if not action and not why:
                ok = True
                return
            whose = self._whose(frame) if action else self._in(frame)
            # (Whose a frame is that came and went is not told: a login, a payment or a purchase of one is asked
            # about, once browser-use did something in any page.)
            if not (self.drives(whose) if whose else action and self.reached):
                ok = True
            elif why and _origin(url) != _origin(self.came.get(whose, "")):
                self.record({"kind": "frame", "url": url[:4000], "where": "own-chrome", "status": "refused", "why": why})
            else:
                ok = not action or self._let("", action, method, url, body, whose)
        finally:
            with contextlib.suppress(Gone):
                self.tell(*(("Fetch.continueRequest", {"requestId": p["requestId"]}) if ok else (
                    "Fetch.failRequest", {"requestId": p["requestId"], "errorReason": "BlockedByClient"})))

    # Asks whether a login, a payment or a purchase may be done, whatever the approval mode.
    def _real(self, action: str, url: str, what: str, target: str) -> bool:
        from harness.ui.words import tr

        name = {"login": tr("sign in"), "payment": tr("pay"), "purchase": tr("buy something")}[action]
        head = tr("Browser Use wants to do this in your own Chrome, on {site}: {what}", site=site(url)
                  or plain(url), what=name) + " " + tr("Haskap asks you this in every approval mode.")
        return self._asked(action, [site(url)], head, self.hide(_lines(
            (tr("button or request"), plain(what, 400)), (tr("address"), plain(target, 400)))), whole=False)

    # Asks the person ``head`` with ``body`` (as they see it), and, with ``whole``, offers the whole site.
    # Returns: Whether they said yes.
    def _asked(self, what: str, sites: list[str], head: str, body: str, *, whole: bool) -> bool:
        from harness.ui.words import tr

        named = [s for s in sites if s]
        whole = whole and len(sites) == 1 and bool(named)
        choices = [tr("Allow it"),
                   *([tr("Allow everything on {site} for this run", site=named[0])] if whole else []),
                   tr("Don't allow it")]
        with self.asking:
            got = self.ask(f"{head}\n\n{body}".strip(), choices)
        n = got.get("choice") if got.get("answered") else None
        yes = n is not None and n < len(choices) - 1
        self.keep({"asked": what, "site": ", ".join(named), "what": body,
                   "decision": "unanswered" if n is None else "yes" if yes else "no"})
        if yes and whole and n == 1:
            self.sites.add(named[0])
        return yes

    # ---- what browser-use asks for

    def _url(self, target: str) -> str:
        return str((self.targets.get(target) or {}).get("url") or "")

    # Returns: What is at a point of page ``target`` (None: what has its keys), as the page says it
    #   ({"tag", "kind", "says", "to", "src"}), {} when it cannot be told.
    def _at(self, target: str, x=None, y=None) -> dict:
        sid = self.own.get(target, "")
        for context in sorted(self.worlds.get(sid, ()), reverse=True):
            got = self.told("Runtime.callFunctionOn", {
                "functionDeclaration": _AT, "executionContextId": context, "returnByValue": True,
                "arguments": [{"value": x}, {"value": y}]}, sid)
            value = ((got.get("result") or {}).get("result") or {}).get("value")
            if isinstance(value, str):
                with contextlib.suppress(ValueError):
                    return json.loads(value) if value else {}
            self.worlds[sid].discard(context)
        return {}

    # Returns: The address of the page of tab ``target``'s history that ``params`` names, "" for none.
    def _entry(self, params: dict, target: str) -> str:
        got = self.told("Page.getNavigationHistory", {}, self.own.get(target, "")).get("result") or {}
        return next((str(e.get("url") or "") for e in got.get("entries") or []
                     if e.get("id") == params.get("entryId")), "")

    # Returns: Why a command names the guard's own world of page ``target``, or one not known, as a
    #   context or by an object of it (V8's object ids are "<isolate>.<context>.<number>"), at any
    #   depth; "" when it names none. Code run there could answer the guard for the person.
    def _own_world(self, params, target: str) -> str:
        known = self.known.get(target, {})
        for k, v in params.items() if isinstance(params, dict) else enumerate(params):
            if k in ("contextId", "executionContextId", "uniqueContextId"):
                named = v
            elif str(k).endswith("bjectId"):
                # (One written in another way could still be read as one of the guard's.)
                if not (m := _OBJECT.fullmatch(str(v))):
                    return "that is no object of a page"
                named = int(m[1])
            elif (k in ("worldName", "executionContextName") and v in (WORLD, TELLS)) or (
                    k == "name" and str(v).startswith("__haskap")):
                return "that world is Haskap's own"
            elif isinstance(v, dict | list):
                if why := self._own_world(v, target):
                    return why
                continue
            else:
                continue
            # (One just made is told of within the moment.)
            for _ in range(40):
                if named in known or target not in self.own:
                    break
                time.sleep(0.05)
            if known.get(named, target in self.own):
                return "that context is Haskap's own, or gone"
        return ""

    # Returns: ``params`` with the context they name by its number named by the id no other ever has: a command waits
    #   while a page changes, and the number may then be the guard's.
    def _by_unique(self, method: str, params: dict, target: str) -> dict:
        by = {"Runtime.evaluate": "contextId", "Runtime.callFunctionOn": "executionContextId"}.get(method, "")
        unique = self.unique.get(target, {}).get(params.get(by)) if "uniqueContextId" not in params else None
        return {**{k: v for k, v in params.items() if k != by}, "uniqueContextId": unique} if unique else params

    # Returns: What ``method`` is: "looks", "asks", "always" (asked in every mode) or why it is refused.
    def rule(self, method: str, params: dict, target: str) -> str:
        from harness.runtime import browser_relay

        part = method.partition(".")[0]
        # (The person went on in that tab to a page that is none of the web's: a file, their settings.)
        if target in self.targets and not shown(self.targets[target]) and method != "Target.detachFromTarget":
            return "the person has something else than a page of the web open in that tab now"
        if why := self._own_world(params, target):
            return why
        if method == "Runtime.runScript" and "executionContextId" in params:
            return "run it in that context with Runtime.evaluate"
        # (One of no named world is put in the guard's too, in the place of what it uses.)
        if method == "Runtime.addBinding" and not params.get("executionContextName"):
            return "name the world it is for (executionContextName)"
        if method in REFUSED:
            return REFUSED[method]
        if part in REFUSED_PARTS:
            return OWN_CHECK if part == "Fetch" else NOT_HERE
        if method in LOOKS or (method == "Page.addScriptToEvaluateOnNewDocument"
                               and params.get("source") in self.harmless and params.get("worldName")):
            return "looks"
        if method in SIGN_INS | CHANGED_SIGN_INS | PERMISSIONS:
            return "always"
        if method in ("Page.navigate", "Target.createTarget"):
            url = str(params.get("url") or "")
            if why := browser_relay.navigation_refusal(url, local=self.local):
                return why
            if url not in ("", "about:blank") and self.opened >= self.pages:
                return f"the run's page-visit limit is reached ({self.pages} more when it began)"
            return "looks" if method != "Page.navigate" and url in ("", "about:blank") else "asks"
        if method == "Page.navigateToHistoryEntry":
            return browser_relay.navigation_refusal(self._entry(params, target) or "none:", local=self.local) or "asks"
        if method in ("Target.closeTarget", "Page.close"):
            return "looks" if str(params.get("targetId") or target) in self.tabs else "asks"
        if method == "Target.attachToTarget":
            if params.get("flatten") is not True:
                return FLAT
            info = self.targets.get(str(params.get("targetId")), {})
            # (One a page of its own opened is held to where Haskap opens any.)
            return "there is no such page" if not shown(info) else \
                info.get("openerId") in self.own and \
                browser_relay.navigation_refusal(str(info.get("url") or ""), local=self.local) or "looks"
        if method == "Target.setAutoAttach":
            if params.get("autoAttach") and (params.get("flatten") is not True or not target):
                return FLAT
            return "looks"
        if method == "DOM.setFileInputFiles":
            return "asks" if isinstance(params.get("files"), list) else "its files are no list"
        if method == "Input.dispatchDragEvent" and (params.get("data") or {}).get("files"):
            return "a page is given files with upload_file"
        if method == "Page.handleJavaScriptDialog":
            return "asks" if params.get("accept") else "looks"
        if method == "Input.dispatchMouseEvent":
            kind, held = params.get("type"), self.pressed.get(target)
            if kind == "mouseWheel" or kind == "mouseMoved" and (held is None or held[2]):
                return "looks"
            # (A press and its release in one place are the click the person was asked about.)
            return "looks" if kind in ("mouseMoved", "mouseReleased") and held and not held[2] \
                and not _away(params, held) else "asks"
        if method == "Input.dispatchKeyEvent" and params.get("type") == "keyUp":
            return "looks"
        return "asks"

    # Returns: (what the person is told of the command, the sites it works on, what it was told from):
    #   asked again after their yes, it has to be the same. ``cookies``: it is JavaScript that reads the page's.
    def _told_of(self, method: str, params: dict, target: str, cookies: bool = False) -> tuple[str, list[str], str]:
        from harness.ui.words import tr

        url = self._url(target)
        sites, lines, at = [site(url)], [], {}
        if method in ("Page.navigate", "Target.createTarget"):
            to = str(params.get("url") or "")
            what, lines = tr("open an address"), [(tr("address"), plain(to, SHOWN))]
            sites = [site(to)]
            if method == "Page.navigate" and target not in self.tabs and site(url) not in self.sites \
                    and site(url) != site(to):
                sites = ["", *sites]
                lines.append((tr("in place of"), plain(url, 400)))
        elif method == "Input.dispatchMouseEvent":
            held, kind = self.pressed.get(target), params.get("type")
            drags = kind == "mouseMoved" and held is not None
            at = self._at(target, *(held[:2] if drags else (params.get("x"), params.get("y"))))
            what = tr("drag what it pressed") if drags else \
                tr("drop what it dragged here") if kind == "mouseReleased" and held else tr("click")
        elif method == "Input.dispatchKeyEvent":
            at = self._at(target)
            enter = _enters(params)
            what = tr("press {key}", key=_key_name(params)) \
                if enter or len(str(params.get("key") or "")) != 1 or not at.get("edits") else \
                tr("type in a field, key by key (your yes is for this field)")
            # (What is no one key is shown whole.)
            lines = _named(params) if enter and params.get("commands") or not _one_key(params) else []
        elif method == "Input.insertText":
            at = self._at(target)
            what = tr("type text")
            text = str(params.get("text") or "")
            lines = [(tr("text"), tr("{n} characters, hidden here: a password field", n=len(text))
                      if at.get("secret") else text)]
        elif method in _TRIED and params.get("objectId") in self.inputs:
            what = tr("give a page files")
            key, meta = (a["value"] for a in params["arguments"])
            sizes = self.pieces.get((target, key), {})
            lines = [(tr("files"), "\n".join(f"{plain(m[0])} ({sum(sizes.get(n, {}).values()):,} B)"
                                         for n, m in enumerate(meta)))]
        elif method in _TRIED:
            what = tr("read your browser's cookies, which are your sign-ins") if cookies else \
                tr("run JavaScript that changes something")
            lines = [(tr("code"), str(params.get("expression") or params.get("functionDeclaration") or "")),
                     *([(tr("its values"), json.dumps(params["arguments"], ensure_ascii=False))]
                       if params.get("arguments") else [])]
        elif method == "DOM.setFileInputFiles":
            what = tr("give a page files")
            lines = [(tr("files"), "\n".join(f"{Path(f).name} ({os.path.getsize(f):,} B)"
                                         for f in params["files"]))]
        elif method in ("Target.closeTarget", "Page.close"):
            what = tr("close a tab of yours")
            closed = self._url(str(params.get("targetId") or target))
            sites, lines = [""], [(tr("tab"), plain(closed, 400))]
        elif method in SIGN_INS:
            what = tr("read your browser's cookies, which are your sign-ins")
            sites = [""]
        elif method in CHANGED_SIGN_INS:
            what = tr("change or clear your browser's cookies, which are your sign-ins")
            sites, lines = [""], _named(params)
        elif method == "Page.navigateToHistoryEntry":
            to = self._entry(params, target)
            what, sites, lines = tr("open an address"), ["", site(to)], [(tr("address"), plain(to, SHOWN))]
        elif method == "Page.reload":
            what = tr("load the page again")
        elif method == "Page.handleJavaScriptDialog":
            what, lines = tr("say yes to what the page asks"), _named(params)
        else:
            what = plain(method, 100)
            lines = _named(params)
        if at:
            lines = [(tr("element"), " ".join(x for x in (plain(at.get("kind"), 40).lower(),
                                                 f"“{plain(at.get('says'))}”" if at.get("says") else "")
                                     if x)),
                     *([(tr("leads to"), plain(at["to"], 400))] if at.get("to") else []),
                     *([(tr("in a frame of"), plain(at["src"], 400))] if at.get("src") else []), *lines]
            if at.get("tag") in ("IFRAME", "FRAME"):
                # (A frame can be another site's: the page's own yes does not cover it.)
                sites = ["", *sites]
        return what, sites, self.hide(_lines(*lines))

    # Returns: None when the command may be done, else why not. Asks when the mode or the command's
    #   kind has it asked (``always``).
    def _allowed(self, method: str, params: dict, target: str, always: bool) -> str | None:
        from harness.ui.words import tr

        if not always and self.mode() == "full_auto":
            return None
        cookies = always and method in _TRIED
        what, sites, body = self._told_of(method, params, target, cookies)
        whole = not always
        if whole and len(sites) == 1 and sites[0] and sites[0] in self.sites:
            return None
        named = ", ".join(s for s in sites if s)
        head = tr("Browser Use wants to do this in your own Chrome, on {site}: {what}", site=named,
                  what=what) if named else \
            tr("Browser Use wants to do this in your own Chrome: {what}", what=what)
        parts = [body[i:i + SHOWN] for i in range(0, len(body), SHOWN)] or [""]
        for n, part in enumerate(parts[:-1], 1):
            with self.asking:
                got = self.ask("{}\n\n{}\n\n{}".format(head, tr("(Part {n} of {total})", n=n, total=len(parts)),
                                                   part), [tr("Show the rest"), tr("Don't allow it")])
            if not got.get("answered") or got.get("choice") != 0:
                self.keep({"asked": method, "site": named, "what": body,
                           "decision": "no" if got.get("answered") else "unanswered"})
                return "the person did not allow it: nothing was done"
        if not self._asked(method, sites, head, parts[-1], whole=whole):
            return "the person did not allow it: nothing was done"
        if self._told_of(method, params, target, cookies) != (what, sites, body):
            return ("the page changed while the person was asked: nothing was done. Look at it again "
                    "before you try once more")
        return None

    # Does one command of ``client`` the person may have to be asked about first.
    # Returns: Its whole answer, {"result"} or {"error"}.
    def _do(self, client: _Client, method: str, params: dict, sid: str, target: str, always: bool) -> dict:
        try:
            why = self._allowed(method, params, target, always)
            if why is not None:
                return _error(why)
            if method == "Input.dispatchKeyEvent":
                self.typing[target] = self._field(target)
            return self._change(client, method, params, sid, target)
        except Gone as exc:
            return _error(str(exc))

    # Does a command that changes something, which the person, their approval mode or their yes to the
    #   whole site allowed. Returns: Its whole answer.
    def _change(self, client: _Client, method: str, params: dict, sid: str, target: str) -> dict:
        page = self.page_of.get(target, target)
        if page:
            self._works(page)
        self.reached |= self.origins.get(page, set())
        if method == "Target.createTarget":
            return self._open(params)
        if method == "Page.navigate":
            # (Never as if the person had typed it: _moved_on.)
            params = {**params, "transitionType": "link"}
        got = self.told(method, params, sid, wait=COMMAND_S)
        if method == "Input.dispatchMouseEvent" and "result" in got:
            kind, held = params.get("type"), self.pressed.get(target)
            if kind == "mousePressed":
                self.pressed[target] = (float(params.get("x") or 0), float(params.get("y") or 0), False)
            elif kind == "mouseReleased":
                self.pressed.pop(target, None)
            elif kind == "mouseMoved" and held and _away(params, held):
                self.pressed[target] = (*held[:2], True)
        return self._after(method, params, got)

    # Opens a tab, watched from before it has a page. Returns: The whole answer to its command.
    def _open(self, params: dict) -> dict:
        got = self.told("Target.createTarget", {"url": "about:blank", **{
            k: v for k, v in params.items() if k in ("width", "height", "newWindow", "background")}})
        target = (got.get("result") or {}).get("targetId")
        if target:
            self.tabs.add(target)
            self.watch(target)
            if (url := str(params.get("url") or "about:blank")) != "about:blank":
                self.told("Page.navigate", {"url": url}, self.own[target], wait=COMMAND_S)
        return got

    def _after(self, method: str, params: dict, got: dict) -> dict:
        result = got.get("result")
        if isinstance(result, dict):
            if method == "Target.getTargets":
                result["targetInfos"] = [t for t in result.get("targetInfos") or [] if shown(t)]
            elif method == "Target.getTargetInfo" and not shown(result.get("targetInfo") or {}):
                return _error("there is no such page")
            elif method == "Page.getNavigationHistory":
                # (A file or a settings page the person had open in that tab is not named.)
                result["entries"] = [e if shown({"type": "page", "url": e.get("url")}) else {
                    **e, **{k: "" for k in ("url", "userTypedURL", "title") if k in e}} for e in result.get("entries") or []]
        return got

    # Returns: The field of page ``target`` that has its keys, as it is told from another.
    def _field(self, target: str) -> tuple:
        at = self._at(target)
        return (self._url(target), *(at.get(k) for k in ("tag", "n", "kind", "says", "to"))) \
            if at.get("edits") else ()

    # One command of ``client``: answered at once (with what Chrome says, why it is refused, or the
    #   ticket it is asked about with).
    def command(self, client: _Client, msg: dict) -> dict:
        method, params = str(msg.get("method") or ""), msg.get("params") or {}
        sid = str(msg.get("sessionId") or "")
        if not isinstance(params, dict):
            return _error("its parameters are no object")
        if method == "Haskap.answer":
            return self._answer(str(params.get("ticket") or ""))
        if sid and sid not in client.sessions:
            return {"error": {"code": -32001, "message": f"Session with given id not found: {sid}"}}
        target = client.sessions.get(sid, "")
        if method == "Target.attachToBrowserTarget":
            return self._attached(client, self.told(method, params), "")
        if method == "Target.getTargetInfo" and not params.get("targetId") and target:
            params = {"targetId": target}
        if method == "Target.detachFromTarget" and str(params.get("sessionId") or "") not in client.sessions:
            return _error("that session is not this connection's")
        if method in ("Page.navigate", "Target.createTarget") and params.get("url"):
            # (What the person is shown is what is opened, to the letter.)
            try:
                params = {**params, "url": spelled(str(params["url"]))}
            except ValueError:
                return _error(f"Haskap refused {method}: the address cannot be read")
        rule = self.rule(method, params, target)
        params = self._by_unique(method, params, target)
        if rule == "asks" and self._looks_after_all(method, params, sid, target):
            rule = "looks"
        # (In Full auto too: only what changed something is its doing from then on.)
        if rule == "asks" and method in _TRIED and (got := self._tried(method, params, sid, target)) is not None:
            return got
        if rule == "asks" and method in _TRIED and self._reads_cookies(method, params, sid, target):
            rule = "always"
        if rule == "asks" and method == "DOM.setFileInputFiles":
            try:
                params = {**params, "files": [self.upload(str(f)) for f in params["files"]]}
            except ValueError as exc:
                rule = f"a page is given files of the run's Library only: {exc}"
        if rule not in ("looks", "asks", "always"):
            self.record({"kind": "command", "status": "refused", "method": method[:100], "why": rule,
                         "where": "own-chrome"})
            return _error(f"Haskap refused {method}: {rule}")
        if rule == "asks" and self.mode() == "full_auto":
            return self._change(client, method, params, sid, target)
        if rule == "looks":
            if method == "Target.attachToTarget":
                self.watch(str(params["targetId"]))
                return self._attached(client, self.told(method, params), str(params["targetId"]))
            # (What the page does on it is browser-use's doing.)
            if method in _STIRS:
                return self._change(client, method, params, sid, target)
            got = self._after(method, params, self.told(method, params, sid, wait=COMMAND_S))
            if method == "Runtime.callFunctionOn" and \
                    (drawn := ((got.get("result") or {}).get("result") or {}).get("objectId")):
                self.marks.add(drawn)
            return got
        ticket = secrets.token_hex(16)
        self.tickets[ticket] = _Ticket(
            lambda: self._do(client, method, params, sid, target, rule == "always"))
        return {"error": {"code": -32050, "message":
                          f"Haskap asks the person about this first ({ASKS}{ticket})"}}

    # Returns: Whether a command that is a change is none to ask about: the marks browser-use draws
    #   around what it reached (its own fixed code, highlight.py), and the next key in the field the
    #   person let it type in.
    def _looks_after_all(self, method: str, params: dict, sid: str, target: str) -> bool:
        if method == "Runtime.callFunctionOn":
            return self._own_code(params, sid, target)
        if method == "Runtime.evaluate" and params.get("expression") in self.called \
                and not set(params) - _OWN_LOOK:
            # (Its look at the page is no click of the person's, which would let the page open windows.)
            params["userGesture"] = False
            return True
        if method == "Input.dispatchKeyEvent" and not _enters(params) and self.typing.get(target):
            return self._field(target) == self.typing[target]
        return False

    # Returns: Whether a call is of browser-use's own code that changes nothing of a page's. That code says
    #   "this", which an object made for it could answer with code of its own: an element of the page is looked
    #   up anew for it (``params`` then names that one), and only what it drew itself is taken away.
    def _own_code(self, params: dict, sid: str, target: str) -> bool:
        code = str(params.get("functionDeclaration") or "")
        name, given = self.harmless.get(code), params.get("arguments") or []
        if name is None or set(params) - _OWN_CALL or not isinstance(given, list) \
                or any(set(a) - {"value"} for a in given):
            return False
        values = [a.get("value") for a in given]
        if name == "TAKES_AWAY":
            return params.get("objectId") in self.marks
        if name in _HANDS_OVER and not (values and _KEY.fullmatch(str(values[0]))):
            return False
        named = _OBJECT.fullmatch(str(params.get("objectId")))
        node = (self.told("DOM.describeNode", {"objectId": params.get("objectId")}, sid).get("result") or {}
                ).get("node")
        if not named or not node:
            return False
        real = self.told("DOM.resolveNode", {
            "backendNodeId": node["backendNodeId"], "executionContextId": int(named[1]),
            **{k: v for k, v in params.items() if k == "objectGroup"}}, sid).get("result")
        if not real:
            return False
        params["objectId"] = real["object"]["objectId"]
        if name == "PUT":
            _key, n, piece, data = values
            self.pieces.setdefault((target, str(_key)), {}).setdefault(int(n), {})[int(piece)] = \
                len(base64.b64decode(data))
        if name == "SET":
            _key, files = values
            if all(isinstance(x, str) for f in files for x in f):
                self.inputs.add(params["objectId"])
            return False
        return True

    # Returns: Whether the world that JavaScript is to run in is one where reading the page's cookies is no mere look.
    def _in_fence(self, method: str, params: dict, target: str) -> bool:
        if named := _OBJECT.fullmatch(str(params.get("objectId") or "")):
            n = int(named[1])
        elif "uniqueContextId" in params:
            n = next((n for n, u in list(self.unique.get(target, {}).items()) if u == params["uniqueContextId"]), None)
        elif (n := params.get("contextId" if method == "Runtime.evaluate" else "executionContextId")) is None:
            # (The page's own.)
            return method == "Runtime.evaluate"
        # (One just made is fenced within the moment.)
        for _ in range(20):
            if (target, n) in self.fenced:
                return True
            time.sleep(0.05)
        return False

    # Runs JavaScript in V8's way to look without changing.
    # Returns: Its answer, None when it was stopped at a change (nothing was done then).
    def _tried(self, method: str, params: dict, sid: str, target: str) -> dict | None:
        # (What an async function answers with is asked for its "then" after the look is over.)
        if "async" in str(params.get("expression") or params.get("functionDeclaration") or ""):
            return None
        if set(params) - _TRIED[method] or any(
                not _NUMBER.fullmatch(str(a["unserializableValue"]))
                for a in params.get("arguments") or [] if "unserializableValue" in a) or not self._in_fence(
                    method, params, target):
            return None
        made = ""
        if method == "Runtime.callFunctionOn":
            # (That way holds for what the function does, not for what its text does while it is read as
            # one: read first as an expression, for which it does.)
            named = _OBJECT.fullmatch(str(params.get("objectId") or ""))
            where = self._by_unique("Runtime.evaluate", {"contextId": int(named[1])}, target) if named else {
                k: params[n] for k, n in (("contextId", "executionContextId"),
                                          ("uniqueContextId", "uniqueContextId")) if n in params}
            read = self.told("Runtime.evaluate", {
                "expression": f"({params.get('functionDeclaration')})", "throwOnSideEffect": True,
                "silent": True, **where}, sid, wait=COMMAND_S)
            result = read.get("result") or {}
            if not where or "error" in read or _stopped(result):
                return None
            if "exceptionDetails" in result:
                return read
            made = (result.get("result") or {}).get("objectId") or ""
            if (result.get("result") or {}).get("type") != "function":
                return _error("Given expression does not evaluate to a function")
            params = {**params, "functionDeclaration": "function (f, ...a) { return f.apply(this, a) }",
                      "arguments": [{"objectId": made}, *(params.get("arguments") or [])]}
        try:
            return self._looked(method, params, sid)
        finally:
            if made:
                self.send("Runtime.releaseObject", {"objectId": made}, sid, lambda _m: None)

    # Returns: Whether JavaScript that is no mere look reads the page's cookies first, before it changes anything.
    def _reads_cookies(self, method: str, params: dict, sid: str, target: str) -> bool:
        code = str(params.get("expression") or "") if method == "Runtime.evaluate" else \
            f"({params.get('functionDeclaration')}).call(document)"
        # (As in _tried: what comes after the look is over would run.)
        if target not in self.tells or "async" in code:
            return False
        got = self.told("Runtime.evaluate", {"expression": code, "contextId": self.tells[target], "throwOnSideEffect": True,
                                             "silent": True, "timeout": 2000}, sid, wait=COMMAND_S).get("result") or {}
        return _NAMED in str(((got.get("exceptionDetails") or {}).get("exception") or {}).get("description") or "")

    def _looked(self, method: str, params: dict, sid: str) -> dict | None:
        got = self.told(method, {**params, "throwOnSideEffect": True, "awaitPromise": False, "userGesture": False,
                                 "returnByValue": False}, sid, wait=COMMAND_S)
        result = got.get("result") or {}
        what = result.get("result") or {}
        # (A promise is waited for by no look.)
        if _stopped(result) or (params.get("awaitPromise") and what.get("subtype") == "promise"):
            return None
        if not params.get("returnByValue") or "exceptionDetails" in result or not what.get("objectId"):
            return got
        try:
            copied = self.told("Runtime.callFunctionOn", {
                "functionDeclaration": _COPY, "objectId": what["objectId"], "throwOnSideEffect": True,
                "returnByValue": True, "silent": True}, sid, wait=COMMAND_S).get("result") or {}
        finally:
            self.send("Runtime.releaseObject", {"objectId": what["objectId"]}, sid, lambda _m: None)
        try:
            value = json.loads((copied.get("result") or {}).get("value"))
        except (TypeError, ValueError):
            return None
        return {**got, "result": {**result, "result": {
            **{k: v for k, v in what.items() if k != "objectId"}, "value": value}}}

    def _attached(self, client: _Client, got: dict, target: str) -> dict:
        if opened := (got.get("result") or {}).get("sessionId"):
            client.sessions[opened] = target
        return got

    # Returns: The answer of the command asked about under ``ticket``, or that there is none yet.
    def _answer(self, ticket: str) -> dict:
        t = self.tickets.get(ticket)
        if t is None:
            return _error("Haskap asks nobody about that")
        with self.lock:
            first, t.begun = not t.begun, True
        if first:

            def run() -> None:
                try:
                    t.answer = t.run()
                except Exception as exc:  # noqa: BLE001 - told, and nothing was done
                    t.answer = _error(f"Haskap could not ask ({exc}): nothing was done")
                finally:
                    t.done.set()

            threading.Thread(target=run, daemon=True, name="own-chrome-ask").start()
        if not t.done.wait(POLL_S):
            return {"error": {"code": -32050, "message": f"the person was asked ({ASKS}{ticket})"}}
        self.tickets.pop(ticket, None)
        return t.answer or _error("the person's browser is closed")

    # Serves one connection of the run's (a websocket) until it ends.
    def serve(self, ws) -> None:
        c = _Client(ws)
        self.clients[id(c)] = c
        try:
            for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    c.going.acquire()
                    threading.Thread(target=self._one, args=(c, msg), daemon=True).start()
        except Exception:  # noqa: BLE001, S110 - the connection ended
            pass
        finally:
            c.out.put(None)
            self.clients.pop(id(c), None)
            for sid in [s for s, t in c.sessions.items() if t]:
                with contextlib.suppress(Gone):
                    self.send("Target.detachFromTarget", {"sessionId": sid}, "", lambda _m: None)

    def _one(self, c: _Client, msg: dict) -> None:
        try:
            got = self.command(c, msg)
        except (Gone, ValueError, TypeError, KeyError, AttributeError) as exc:
            got = _error(f"Haskap could not do that ({exc})")
        finally:
            c.going.release()
        c.send({"id": msg.get("id"), **{k: got[k] for k in ("result", "error") if k in got},
                **({"sessionId": msg["sessionId"]} if msg.get("sessionId") else {})})

    # Gives every page back to the person, and closes the empty tabs browser-use opened and left; one
    #   with a page in it stays for them.
    def tidy(self) -> None:
        self._say("globalThis.__haskapGuardUntil = 0")
        for target in self.tabs:
            if self._url(target) in ("", "about:blank"):
                with contextlib.suppress(Gone):
                    self.told("Target.closeTarget", {"targetId": target}, wait=3)


# One connection of the run's: its sessions ({session: its page, "" for the browser's}).
class _Client:

    def __init__(self, ws) -> None:
        self.ws, self.sessions, self.lock = ws, {}, threading.Lock()
        self.out: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self.unread = 0
        self.going = threading.BoundedSemaphore(AT_ONCE)
        threading.Thread(target=self._write, daemon=True, name="own-chrome-out").start()

    # (Never waited for: a run that is stopped while the person is asked reads nothing, and the person's whole browser
    #   waits for the relay.)
    def send(self, msg: dict) -> None:
        text = json.dumps(msg)
        with self.lock:
            self.unread += len(text)
            over = self.unread > UNREAD
        if over:
            threading.Thread(target=self.close, daemon=True).start()
        else:
            self.out.put(text)

    def _write(self) -> None:
        with contextlib.suppress(Exception):
            while (text := self.out.get()) is not None:
                self.ws.send(text)
                with self.lock:
                    self.unread -= len(text)

    def close(self) -> None:
        self.out.put(None)
        with contextlib.suppress(Exception):
            self.ws.close()

    # Hands on one of Chrome's events on session ``sid``: nothing of pages it may not know of, and no
    #   cookies, which the headers as they were sent hold.
    def event(self, sid: str, method: str, p: dict, msg: dict) -> None:
        if method in ("Target.targetCreated", "Target.targetInfoChanged") \
                and not shown(p.get("targetInfo") or {}):
            return
        if method == "Target.attachedToTarget":
            if not shown(p.get("targetInfo") or {}):
                return
            self.sessions[p["sessionId"]] = p["targetInfo"]["targetId"]
        elif method == "Target.detachedFromTarget":
            self.sessions.pop(p.get("sessionId"), None)
        elif method.startswith("Network."):
            msg = {**msg, "params": _no_cookies(p)}
        self.send(msg)


_HEADERS = re.compile(r"(?i)(.*headers)")
_SECRET_HEADERS = frozenset({"cookie", "set-cookie", "set-cookie2", "authorization", "proxy-authorization"})


# Returns: ``value``, a part of an event of the network's, without the cookies and sign-ins that its headers and its own
#   lists hold.
def _no_cookies(value):
    if isinstance(value, list):
        return [_no_cookies(v) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for k, v in value.items():
        if k in ("associatedCookies", "blockedCookies", "exemptedCookies"):
            out[k] = []
        elif k.lower().endswith("headerstext"):
            continue
        elif _HEADERS.fullmatch(k) and isinstance(v, dict):
            out[k] = {n: x for n, x in v.items() if n.lower() not in _SECRET_HEADERS}
        else:
            out[k] = _no_cookies(v)
    return out


# Returns: Whether the mouse of ``params`` is somewhere else than where it was ``held`` down.
def _away(params: dict, held: tuple) -> bool:
    return max(abs(float(params.get("x") or 0) - held[0]), abs(float(params.get("y") or 0) - held[1])) > 3


def _named(params: dict) -> list[tuple[str, str]]:
    return [(plain(k, 60), v if isinstance(v, str) else json.dumps(v, ensure_ascii=False))
            for k, v in params.items()]


# Returns: Whether ``result`` of some JavaScript says that V8 stopped it at a change.
def _stopped(result: dict) -> bool:
    said = (result.get("exceptionDetails") or {}).get("exception") or {}
    return str(said.get("description") or "").startswith(_SIDE_EFFECT)


# Returns: The result in ``got``, the answer to the relay's own command ``method``. Errors: Gone for a refused one.
def _result(method: str, got: dict) -> dict:
    if "result" not in got:
        raise Gone(f"{method}: {(got.get('error') or {}).get('message') or 'refused'}")
    return got["result"]


def _error(why: str) -> dict:
    return {"error": {"code": -32000, "message": why}}


def _lines(*rows) -> str:
    return "\n".join(f"{k}: {UNSEEN.sub('', str(v))}" for k, v in rows if v)


# The keys by name that stay in a field, those that may leave it, and their numbers; the names of the keys that write
# something.
_IN_FIELD = {"Backspace": 8, "End": 35, "Home": 36, "ArrowLeft": 37, "ArrowRight": 39, "Delete": 46}
_LEAVES = {"Tab": 9, "Enter": 13, "Escape": 27, "PageUp": 33, "PageDown": 34, "ArrowUp": 38, "ArrowDown": 40}
_WRITES = re.compile(r"Key[A-Z]|(Digit|Numpad)[0-9]|Numpad(Add|Subtract|Multiply|Divide|Decimal|Comma)|Minus|Equal|"
                     r"Bracket(Left|Right)|Backslash|Semicolon|Quote|Backquote|Comma|Period|Slash|"
                     r"Intl(Backslash|Ro|Yen)")


# Returns: Whether all that ``params`` say of a key say the same: a page, or Chrome itself, goes by any of them.
def _one_key(params: dict) -> bool:
    key, code, text = (str(params.get(k) or "") for k in ("key", "code", "text"))
    numbers = {int(params.get(k) or 0) for k in ("windowsVirtualKeyCode", "nativeVirtualKeyCode")} - {0}
    if len(key) != 1:
        return text in ("", {"Enter": "\r", "Tab": "\t"}.get(key, "")) and code in ("", key) \
            and numbers <= {_IN_FIELD.get(key) or _LEAVES.get(key)}
    return key.isprintable() and {text, str(params.get("unmodifiedText") or "")} <= {"", key, key.lower(), key.upper()} \
        and (code in ("", key) or code == "Space" and key == " " or bool(_WRITES.fullmatch(code))) \
        and all(n in (ord(key), ord(key.upper()[0])) or 186 <= n <= 226 for n in numbers)


# Returns: Whether the key of ``params`` is one that may send or leave (Enter, Tab, Escape, a shortcut), or
#   is not the same key in all that is said of it.
def _enters(params: dict) -> bool:
    key, code = str(params.get("key") or ""), str(params.get("code") or "")
    held = int(params.get("modifiers") or 0) & ~8
    chosen = str(params.get("commands") or "[]").lower() in ("[]", "['selectall']")
    return not (len(key) == 1 or key in _IN_FIELD) or not chosen or not _one_key(params) or (
        bool(held) and (key.lower() != "a" or code.lower() not in ("", "a", "keya")))


# Returns: The key of ``params`` with the keys held down with it ("Ctrl+v"), as a question names it.
def _key_name(params: dict) -> str:
    held = int(params.get("modifiers") or 0)
    names = [n for bit, n in ((2, "Ctrl"), (1, "Alt"), (4, "Meta"), (8, "Shift")) if held & bit]
    return "+".join([*names, plain(params.get("key") or params.get("text") or params.get("code"), 40)])


def _header(req: dict, name: str) -> str:
    return next((str(v) for k, v in (req.get("headers") or {}).items() if k.lower() == name), "")


# Returns: The body of Chrome's paused request ``req`` as text.
def _body(req: dict) -> str:
    parts = [base64.b64decode(e.get("bytes") or "") for e in (req.get("postDataEntries") or [])[:64]]
    return b"".join(parts).decode("utf-8", "replace")[:1_000_000] or str(req.get("postData") or "")[:1_000_000]


# The code of browser-use's own (its pinned source) that V8 cannot tell from a change, and that changes
# nothing of a page's: the corners it draws around what it reached, its look at a node (scrolled to first), its
# taking a mark of its own off a tab's title, and the pieces of a file it made, put beside the page until the
# person is asked whether the page is given it (SET, which is a change).
_HARMLESS = {"browser_use/repl/highlight.py": ("DRAW_JS",),
             "browser_use/repl/worker.py": ("UNMARK_JS",),
             "browser_use/remote_upload.py": ("PUT", "SET"),
             "browser_use/ax.py": ("PROBE_JS", "VISIBLE_JS", "POINT_JS", "CENTER_JS", "KIND_JS", "MOVED_JS",
                                   "ACTIVE_VALUE_JS", "VALUE_JS")}
# (Written in its functions, not as constants.)
_IN_CODE = {"function () { this.remove() }": "TAKES_AWAY",
            "function (key) { delete this.ownerDocument.defaultView[key] }": "CLEAR"}
_HANDS_OVER, _KEY = frozenset({"PUT", "SET", "CLEAR"}), re.compile(r"__buUpload[0-9a-f]{8}")
_OWN_CALL = frozenset({"functionDeclaration", "objectId", "arguments", "returnByValue", "objectGroup",
                       "awaitPromise", "silent"})
_OWN_LOOK = frozenset({"expression", "timeout", "awaitPromise", "returnByValue", "userGesture"})


# Returns: {that code: its name}, read from the pinned source ``source``.
def harmless(source: Path) -> dict[str, str]:
    import ast

    out = dict(_IN_CODE)
    for name, constants in _HARMLESS.items():
        try:
            tree = ast.parse((Path(source) / name).read_text("utf-8"))
        except (OSError, SyntaxError, ValueError):
            continue
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) \
                    and node.targets[0].id in constants:
                with contextlib.suppress(ValueError):
                    out[ast.literal_eval(node.value)] = node.targets[0].id
    return out


# Connects to the person's open browser, asking them to turn its debugging on while it is off.
# Returns: (the connection, the browser's name). Errors: Gone, saying why, when there is none.
def connect(ask) -> tuple[object, str]:
    from websockets.sync.client import connect as ws_connect

    from harness.ui.words import tr

    while (found := endpoint()) is None:
        got = ask(tr(
            "Browser Use is to work in the Chrome you have open, and Chrome does not let it in yet. In "
            "Chrome, open chrome://inspect/#remote-debugging and tick “Allow remote debugging for this "
            "browser instance” (Chrome 144 or newer). Chrome then asks you itself each time a run "
            "connects."), [tr("I turned it on"), tr("Don't use my Chrome")])
        if not got.get("answered") or got.get("choice") != 0:
            raise Gone("The person's own Chrome is not open to Browser Use: nothing was done.")
    try:
        return ws_connect(found[0], max_size=MAX_MESSAGE, open_timeout=ALLOW_S, compression=None,
                          ping_interval=None, proxy=None), found[1]
    except Exception as exc:
        raise Gone("Chrome did not let Browser Use in (its own question was declined, or nobody "
                   f"answered it): {type(exc).__name__}.") from exc


# Returns: A text without the secret values the person gave the run (``folder``/browser-sensitive.json, as
#   its adapter wrote it): each as <secret:its name>.
def hiding(folder: Path) -> Callable[[str], str]:
    values: list[tuple[str, str]] = []
    with contextlib.suppress(OSError, ValueError, AttributeError):
        doc = json.loads((folder / "browser-sensitive.json").read_text("utf-8"))
        for name, v in doc.items():
            values += v.items() if isinstance(v, dict) else [(name, v)]
    values = sorted(((n, v) for n, v in values if isinstance(v, str) and len(v) > 3),
                    key=lambda x: -len(x[1]))

    def hide(text: str) -> str:
        for name, v in values:
            for form in {v, json.dumps(v)[1:-1]}:
                text = text.replace(form, f"<secret:{name}>")
        return text

    return hide


# The runs whose relay was asked for (their folder of senders): one each.
_HELD: set[str] = set()


# The relay of the run whose sender context is ``ctx``, for as long as the run lasts: its socket stands in the
#   run's folder of senders, where the jail may reach and not change it.
# Returns: {"sent", "text"}: why it ended, or could not begin.
def hold(ctx) -> dict:
    from harness import paths
    from harness.runtime import browser_relay
    from harness.ui.words import tr

    def no(why: str) -> dict:
        return {"sent": False, "text": why}

    folder, scratch = Path(ctx.folder), Path(ctx.folder).parent
    folder.mkdir(parents=True, exist_ok=True)
    if str(folder) in _HELD:
        return no("This run was given the person's Chrome, or refused it, already.")
    _HELD.add(str(folder))
    # (Read before any code of the run's model is there to change it.)
    hide = hiding(scratch)

    def keep(doc: dict) -> None:
        fd = os.open(folder / RECORD, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with open(fd, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(doc, ensure_ascii=False) + "\n")

    if ctx.approval() != "full_auto":
        got = ctx.ask(tr(
            "Let Browser Use work in the Chrome you have open, for this run? This step's task asks "
            "for it. It can then read every page open there, with your sign-ins. Before it opens, clicks, "
            "types or changes anything, Haskap asks you and shows you what. Chrome asks you once more "
            "itself."), [tr("Let it"), tr("Don't let it")])
        yes = bool(got.get("answered")) and got.get("choice") == 0
        keep({"asked": "use", "decision": "yes" if yes else "no" if got.get("answered") else "unanswered"})
        if not yes:
            return no("The person does not let Browser Use work in their own Chrome in this run.")
    try:
        ws, browser = connect(ctx.ask)
    except Gone as exc:
        return no(str(exc))

    # The run's Library files alone, each as a copy its jail cannot change while the person is asked.
    library = copy.copy(ctx)
    library.places = (scratch / "workspace" / "library",)

    def upload(path: str) -> str:
        return str(library.file(path, ctx.work("upload") / Path(path).name))

    run_dir = Path(ctx.record).parent if ctx.record else None
    log = browser_relay.Record(run_dir / browser_relay.RECORD if run_dir else None, entry_id=ctx.entry.id)
    at, relay, server = folder / SOCKET, None, None
    try:
        relay = Relay(ws, ask=ctx.ask, mode=ctx.approval, keep=keep, record=log.add, upload=upload,
                      guard=(Path(browser_relay.__file__).parent / "browser_guard.js").read_text("utf-8"),
                      pages=max(0, ctx.pages - (browser_relay.pages_visited(run_dir) if run_dir else 0)),
                      local=paths.local_only(), harmless=harmless(ctx.entry.source_dir),
                      hide=hide)
        log.add({"kind": "browser", "status": "started", "where": "own-chrome", "browser": browser})
        server = _door(relay, folder)
        while not ctx.gone() and not relay.closed.wait(0.3):
            pass
        ended = relay.closed.is_set()
        relay.tidy()
        return no("The person's Chrome was closed.") if ended else {"sent": True, "text": ""}
    except (Gone, OSError) as exc:
        return no(f"The person's Chrome could not be used: {exc}")
    finally:
        if server is not None:
            server.shutdown()
        if relay is not None:
            relay.close()
        else:
            with contextlib.suppress(Exception):
                ws.close()
        at.unlink(missing_ok=True)


# Returns: The server of ``relay``'s socket in ``folder``, serving.
def _door(relay: Relay, folder: Path):
    from websockets.sync.server import unix_serve

    from harness.runtime import sock_compat

    (folder / SOCKET).unlink(missing_ok=True)
    # (By its folder's descriptor: a Unix socket's path is capped at 108 bytes. No pings: the run is
    # stopped, and answers none, while the person is asked.)
    fd = os.open(folder, os.O_PATH | os.O_DIRECTORY)
    try:
        server = unix_serve(relay.serve, f"/proc/self/fd/{fd}/{SOCKET}", max_size=MAX_MESSAGE,
                            compression=None, ping_interval=None)
    finally:
        os.close(fd)
    sock_compat.no_files(server.socket)
    (folder / SOCKET).chmod(0o600)
    threading.Thread(target=server.serve_forever, daemon=True, name="own-chrome-door").start()
    return server
