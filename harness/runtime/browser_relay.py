# harness/runtime/browser_relay.py
# Purpose: The browser relay: a browser Haskap runs for one entry run (manifest sandbox.needs
#   "browser"), in a jail of its own, and the only way the entry reaches it, a Chrome
#   DevTools Protocol (CDP) endpoint Haskap serves on the browser's control channel. The
#   entry drives the browser as it would any browser it was given a CDP address for; every
#   message passes through the relay, which sees what a way-out proxy cannot (the page behind
#   an HTTPS host) and holds the browser to Haskap's rules:
#   * every page navigation (each document a frame loads, redirects included) is checked
#     against the same public-address rules as Haskap's fetch before it is sent (http and
#     https only, no credentials in the URL, every address the name resolves to public;
#     harness.runtime.browser_gate.vetted), each page a tab opens counts against the run's
#     page-visit limit, and each is recorded with its URL, time and status in the run's
#     browser.jsonl (beside proxy.jsonl), which the run page shows. A navigation past the
#     limit is refused and the run is stopped (``on_event`` "browser_limit");
#   * a login, a payment or a purchase is stopped for the person's approval, every time,
#     whatever the approval mode: in the page, before it happens (browser_guard.js, in an
#     isolated world of the relay's own in every frame: a form or button with a filled
#     password field, card fields filled, a button or link that buys, checks out, places an
#     order or pays), and on the network, as a backstop for what no event announces (a
#     request whose body names a password or card field, or a POST to a checkout, order,
#     payment or purchase address). Either is held, unsent, while ``on_event``
#     ("browser_approval") asks; ``answer`` sends it on or refuses it. One approval also lets
#     that action's own requests through for APPROVED_FOR_S seconds;
#   * the browser's network goes only through its own way out (BrowserGate: public addresses
#     only, ports 80 and 443), and its jail has no network otherwise; the jail is held to a
#     memory and process limit of its own (MEMORY_MB, TASKS_MAX);
#   * downloads land only in the run's downloads folder (Browser.setDownloadBehavior is set by
#     the relay, and an entry's own setting is held to that folder), each recorded with its
#     URL, size and sha256 when it ends, one past MAX_DOWNLOAD_BYTES cancelled. The run then
#     hands them on as outputs, checked by their kind like every output, and the run's safety
#     check counts them as downloaded this run;
#   * the entry's CDP commands are checked too: a navigation or new tab to anything but an
#     http(s) page the rules allow, or about:blank, is refused; so are the commands that would
#     reach past the browser (exposing the protocol, port tethering, ignoring certificate
#     errors, closing or crashing the browser, a proxy of a context's own), request
#     interception of the entry's own (the relay's must be the only one), a file upload or
#     drop from outside the run's upload folders, and any use of the relay's own world.
# Used by: harness.entries.broker (one BrowserService per launch whose manifest needs a
#   browser; its socket bound into the entry's jail, reached through a forwarder there at
#   http://127.0.0.1:CDP_PORT), tests/entries.
#
# On macOS (``MAC``) the same relay runs with Darwin's pieces, nothing weakened and nothing run
# unconfined: the browser is the signature-verified Google Chrome (``mac_browser``: Developer
# ID team, bundle id and notarization checked again now, harness.runtime.toolchain_install
# .resolve_chrome_executable; never the ad-hoc signed Chrome for Testing), started by
# sandbox-exec under the Chrome tool policy (macos_seatbelt.profile chrome=True: deny default,
# writable only its private folder and the downloads folder, readable only the Chrome app, the
# upload folders and the system's fixed places, Haskap's credentials denied, other processes
# invisible) after that policy's kernel controls pass (confine_check.chrome_problems). Its one
# network endpoint is its gate's socket carried to a loopback TCP port (macos_jail
# .LoopbackRelay, in this trusted process; Seatbelt refuses every other address, port and DNS), its memory and process limit is held by
# Haskap's trusted side polling it (memory_limit.PolledLimit: footprint and process count of
# its process group, SIGKILL past either), and the entry reaches the relay at a loopback TCP
# port of its own (``endpoint``), the one more endpoint the entry's Seatbelt policy is to
# allow: a Seatbelt policy cannot hold a listener to loopback, so no in-jail forwarder can serve
# it there. The relay runs in Haskap's own unconfined process (Seatbelt does not nest).
#
# On Windows (``WIN``) the same relay runs with Windows' pieces, nothing run unconfined: the
# browser is the pinned Chrome Headless Shell (Chrome for Testing's Windows build: the full
# Chrome stops in an AppContainer, whose programs may make a named pipe only under
# \\.\pipe\LOCAL\, where its crash reporter makes its own elsewhere), in an AppContainer
# and job of its own made by Haskap's Windows launcher (harness.platform.windows.windows_jail,
# windows_launch: no capability, so no network but its gate's forwarder in the same container;
# readable only its own folder and the upload folders, writable only its private folders, the
# downloads folder and a kept profile; the job held to MEMORY_MB and TASKS_MAX processes, every
# process ended with it). Chrome's own sandbox cannot run inside an AppContainer (it makes
# restricted tokens and AppContainers of its own for its renderers, which a program in one may
# not), so it runs with --no-sandbox, as on Linux inside bubblewrap: every Chrome process,
# renderers included, is in the browser's AppContainer, which is its sandbox. Its control
# channel is a pair of pipes this process made, handed to Chrome by handle
# (--remote-debugging-io-pipes). The entry reaches the relay as on Linux: its Unix socket
# (Winsock's), served on the entry's own loopback by a forwarder in the entry's container
# (windows_jail.SERVE_MOUNT) on a port of that launch's own, which HASKAP_BROWSER_CDP names.
#
# The design is not browser-use's: any entry that drives Chrome over CDP (Playwright's MCP
# server, an agent's own CDP client) is given the same service by declaring the need. The
# browser is the pinned Chrome Headless Shell the entry's installation holds (manifest
# sandbox.browser), started with its control channel on a pipe (--remote-debugging-pipe),
# so no debugging port exists anywhere; the relay is its only client and the entry is one
# of the relay's. Each entry connection is given a CDP session of its own on the browser
# target (Target.attachToBrowserTarget); the relay's own sessions (one per page and frame,
# attached before the page runs a script) never reach the entry.

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from harness.runtime import file_lock, no_core

RECORD = "browser.jsonl"
# Where the entry's jail finds the relay: its socket, and the in-jail forwarder that makes
# it http://127.0.0.1:CDP_PORT.
CDP_INSIDE = "/run/haskap-browser.sock"
FORWARD_INSIDE = "/run/haskap-browser-forward.py"
CDP_PORT = 9222
CDP_ENV = "HASKAP_BROWSER_CDP"
# Where the entry reads what the browser downloaded (its downloads folder, read-only, each file
# under its download's guid), on this computer.
DOWNLOADS_ENV = "HASKAP_BROWSER_DOWNLOADS"
# The pages one run may visit unless it sets its own limit, and the most it may set.
PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 200
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
# How long one approval also lets that action's own requests through.
APPROVED_FOR_S = 30.0
# While a login, payment or purchase waits for the person, what the page shows is pictured
# every SCREEN_EVERY seconds (for at most SCREEN_FOR) into the run's browser-screens folder,
# beside its record, one PNG per approval: the run's card shows it (Watch its screen,
# harness.ui.run_finish.screen). Only the relay's own session takes it; the entry never sees it.
SCREENS = "browser-screens"
SCREEN_EVERY = 2.0
SCREEN_FOR = 600.0
START_TIMEOUT = 30.0
# Windows: how long a browser's jail may take to start, its launcher waiting its turn for the
# access-list lock behind every other launch on this PC (windows_sandbox.one_change).
WIN_START_TIMEOUT = 1800.0
# The browser's jail runs in a systemd user scope of its own held to this memory (no swap) and
# to this many processes and threads (harness.runtime.memory_limit); one that cannot be given
# them is refused, never started without.
MEMORY_MB = 3072
TASKS_MAX = 512
CALL_TIMEOUT = 30.0
STOP_GRACE = 5.0
MAX_MESSAGE = 256 * 1024 * 1024
WORLD = "haskap-guard"
BINDING = "__haskapGuard"
GUARD_JS = Path(__file__).with_name("browser_guard.js")
# The loopback port the browser's own forwarder listens on inside its jail.
GATE_PORT = 18080
# Chrome's options: the control channel on a pipe, no sandbox of its own (it cannot make a
# user namespace inside Haskap's jail, which confines it instead), every request through the
# gate with loopback not bypassed, and nothing of its own that calls home.
CHROME_FLAGS = ("--headless", "--remote-debugging-pipe", "--no-sandbox",
                "--user-data-dir=/tmp/haskap-browser-profile", "--no-first-run",
                "--no-default-browser-check", "--disable-dev-shm-usage",
                "--disable-background-networking", "--disable-component-update",
                "--disable-sync", "--disable-domain-reliability", "--metrics-recording-only",
                "--no-pings", "--password-store=basic", "--use-mock-keychain", "--mute-audio",
                "--disable-features=MediaRouter,OptimizationHints,Translate",
                f"--proxy-server=http://127.0.0.1:{GATE_PORT}", "--proxy-bypass-list=<-loopback>")
# macOS: Chrome's options there. Its profile and temporary folder are in the relay's private
# folder (a writable grant of its policy) instead of the jail's own /tmp, and its proxy is its
# gate's loopback port; everything else as CHROME_FLAGS.
MAC = sys.platform == "darwin"
_MAC_DROP = ("--user-data-dir=", "--proxy-server=", "--disable-dev-shm-usage")
# Windows: Chrome's options there: CHROME_FLAGS, its control channel on the two pipe handles it
# inherits, and its network service's own sandbox off too (it would set access lists for a
# sandbox of its own on the profile, which an AppContainer's program may not: the
# AppContainer is that sandbox).
WIN = sys.platform == "win32"
_WIN_FEATURES = "--disable-features=MediaRouter,OptimizationHints,Translate,NetworkServiceSandbox"


# Returns: Chrome's options on Windows, its control channel's pipes the inherited handles
#   ``read`` (what it reads) and ``write``, its profile ``profile`` when one is kept.
def win_flags(read: int, write: int, profile: Path | None = None) -> tuple[str, ...]:
    out = []
    for f in CHROME_FLAGS:
        if f.startswith("--disable-features="):
            f = _WIN_FEATURES
        elif f.startswith("--user-data-dir=") and profile is not None:
            f = f"--user-data-dir={profile}"
        out.append(f)
    return (*out, f"--remote-debugging-io-pipes={int(read)},{int(write)}")


# Returns: Chrome's options on a Mac, with its profile in ``profile`` and its proxy ``proxy``.
def mac_flags(profile: Path, proxy: str) -> tuple[str, ...]:
    keep = tuple(f for f in CHROME_FLAGS if not f.startswith(_MAC_DROP))
    return (*keep, f"--user-data-dir={profile}", f"--proxy-server={proxy}")


# Returns: The browser the relay runs on a Mac: the executable of the Google Chrome that passes
#   its Developer ID signature and notarization checks now (toolchain_install
#   .resolve_chrome_executable).
# Errors: BrowserError naming what is missing.
def mac_browser() -> Path:
    from harness.runtime import toolchain_install

    why = toolchain_install.chrome_unavailable()
    if why:
        raise BrowserError(f"the browser relay needs Google Chrome on this Mac, and {why}")
    exe = toolchain_install.resolve_chrome_executable()
    if exe is None:
        raise BrowserError("the browser relay needs Google Chrome on this Mac, one that passes "
                           "its Developer ID signature and notarization checks: install the "
                           "entry again to install it")
    return Path(exe)


# The entry's CDP commands refused whole, with why.
REFUSED = {
    "Target.exposeDevToolsProtocol": "the protocol is not exposed to pages",
    "Target.setRemoteLocations": "the browser connects to no other debugging location",
    "Tethering.bind": "the browser opens no port",
    "Browser.close": "Haskap closes this browser when the run ends",
    "Browser.crash": "Haskap closes this browser when the run ends",
    "Browser.crashGpuProcess": "Haskap closes this browser when the run ends",
    "Browser.executeBrowserCommand": "the browser's own commands are not run",
    "Security.setIgnoreCertificateErrors": "certificate errors are never ignored",
    "Network.setBypassServiceWorker": "",
}
REFUSED = {k: v for k, v in REFUSED.items() if v}
# The entry's commands that may name the relay's own world's context, by parameter.
_CONTEXT_PARAMS = ("contextId", "executionContextId")
_NAVIGATIONS = ("Page.navigate", "Target.createTarget")
# The older request interception, refused like the Fetch domain: the relay's own interception
# of every page load must be the only one.
_INTERCEPTION = frozenset({"Network.setRequestInterception",
                           "Network.continueInterceptedRequest"})
PASSWORD_FIELD = re.compile(r"(^|[^a-z])(pass(word)?|passwd|pwd|passcode|pin)([^a-z]|$)", re.IGNORECASE)
CARD_FIELD = re.compile(r"(card.?num|cc.?num|cc-?number|cardnumber|^cvc$|^cvv2?$|^csc$|"
                        r"security.?code|card.?code|cc-?csc|cc-?exp)", re.IGNORECASE)
PURCHASE_PATH = re.compile(r"/(checkout|check-out|purchase|place[-_]?order|orders?|payments?|"
                           r"pay|buy|donate|cart/submit)(/|$|\?|\.)", re.IGNORECASE)


class BrowserError(RuntimeError):
    pass


# Returns: Why the browser may not load ``url``, or "": only http and https pages with no
#   credentials in the URL, at hosts whose every address is public (the local-only rule under
#   ``local``: loopback only), by the gate's own rules.
def url_refusal(url: str, *, local: bool) -> str:
    from harness.runtime.browser_gate import vetted

    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        return "the address cannot be read"
    scheme = u.scheme.lower()
    if scheme not in ("http", "https"):
        return f"only http and https pages are opened, not {scheme or 'this'}:"
    if u.username is not None or u.password is not None:
        return "an address with a user name or password in it is not opened"
    _found, why = vetted(u.hostname or "", port or (443 if scheme == "https" else 80),
                         local=local)
    return why


# Returns: Why the entry may not navigate a tab to ``url`` (Page.navigate, Target.createTarget),
#   or "": about:blank, or a page url_refusal allows.
def navigation_refusal(url: str, *, local: bool) -> str:
    if url in ("", "about:blank") or url.startswith("about:blank#"):
        return ""
    return url_refusal(url, local=local)


# The most fields a request body is read for; a body naming more is held as sensitive.
FIELD_LIMIT = 1000


# Returns: The field names a request body ``body`` names, read as its ``content_type`` says
#   (multipart/form-data with its boundary, application/json, else form-encoded, and JSON too
#   when the body is a JSON object or list), with whether each has a value: [(name, filled)];
#   None for a body that cannot be read so, or that names more than FIELD_LIMIT fields.
def _fields(body: str, content_type: str = "") -> list[tuple[str, bool]] | None:
    body = body or ""
    msg = Message()
    msg["content-type"] = content_type or "application/x-www-form-urlencoded"
    kind = msg.get_content_type()
    out: list[tuple[str, bool]] = []
    if kind == "multipart/form-data":
        boundary = msg.get_param("boundary")
        if not isinstance(boundary, str) or not boundary:
            return None
        parts = body.split("--" + boundary)
        if len(parts) < 2 and body.strip():
            return None
        for part in parts[1:]:
            if part.startswith("--"):
                break
            head, sep, value = part.lstrip("\r\n").partition("\r\n\r\n")
            if not sep:
                head, sep, value = part.lstrip("\n").partition("\n\n")
            name = re.search(r'(?im)^content-disposition:.*?;\s*name="([^"]*)"', head)
            if not sep or not name:
                return None
            out.append((name.group(1), bool(value.rstrip("\r\n"))))
            if len(out) > FIELD_LIMIT:
                return None
        return out
    text = body.strip()
    if kind == "application/json" or text.startswith(("{", "[")):
        try:
            todo = [json.loads(text)] if text else []
        except ValueError:
            if kind == "application/json":
                return None
            todo = []
        while todo:
            d = todo.pop()
            if isinstance(d, dict):
                for k, v in d.items():
                    out.append((str(k), v not in (None, "", [], {})))
                    todo.append(v)
            elif isinstance(d, list):
                todo.extend(d)
            if len(out) + len(todo) > FIELD_LIMIT:
                return None
        if kind == "application/json":
            return out
    try:
        pairs = parse_qsl(body, keep_blank_values=True, max_num_fields=FIELD_LIMIT)
    except ValueError:
        return None
    return out + [(k, bool(v)) for k, v in pairs]


# Returns: "login", "payment", "purchase" or "" for a request the browser is about to send:
#   one that is not a GET, HEAD or OPTIONS whose body (read as its ``content_type`` says)
#   names a password field with a value (login) or a card field (payment), or that goes to a
#   checkout, order, payment or purchase address (purchase). A body that cannot be read, or
#   names too many fields to read, counts as a login.
def sensitive_request(method: str, url: str, body: str, content_type: str = "") -> str:
    if (method or "GET").upper() in ("GET", "HEAD", "OPTIONS"):
        return ""
    names = _fields(body, content_type)
    if names is None:
        return "login"
    if any(filled and CARD_FIELD.search(n) for n, filled in names):
        return "payment"
    if any(filled and PASSWORD_FIELD.search(n) for n, filled in names):
        return "login"
    try:
        path = urlsplit(url).path
    except ValueError:
        path = ""
    if PURCHASE_PATH.search(path or ""):
        return "purchase"
    return ""


# Returns: A paused request's Content-Type header ("" for none).
def _content_type(request: dict) -> str:
    headers = request.get("headers")
    if not isinstance(headers, dict):
        return ""
    return next((str(v) for k, v in headers.items() if str(k).lower() == "content-type"), "")


# Returns: ``url``'s origin (scheme, host and port), or "" for one that cannot be read.
def _origin(url: str) -> str:
    try:
        u = urlsplit(url)
        scheme = u.scheme.lower()
        port = u.port or {"http": 80, "https": 443}.get(scheme, 0)
    except ValueError:
        return ""
    if not scheme or not u.hostname:
        return ""
    return f"{scheme}://{u.hostname.lower()}:{port}"


# Returns: The text of a paused request's body, from its postDataEntries or postData ("" for
#   none).
def _body(request: dict) -> str:
    entries = request.get("postDataEntries")
    if isinstance(entries, list) and entries:
        parts = []
        for e in entries[:64]:
            raw = (e or {}).get("bytes") if isinstance(e, dict) else None
            if isinstance(raw, str):
                with contextlib.suppress(ValueError):
                    parts.append(base64.b64decode(raw).decode("utf-8", "replace"))
        return "".join(parts)[:1_000_000]
    return str(request.get("postData") or "")[:1_000_000]


# The run's browser record (browser.jsonl): one JSON row per line, appended, never through a
# link.
class Record:

    def __init__(self, path: Path | None, *, entry_id: str = "", launch: str = "") -> None:
        self.path = Path(path) if path else None
        self.entry_id, self.launch = entry_id, launch
        self._lock = threading.Lock()

    # Appends ``row`` with its time, the entry and the launch.
    def add(self, row: dict) -> None:
        if self.path is None:
            return
        line = json.dumps({"ts": datetime.now(UTC).isoformat(timespec="seconds"),
                           "entry_id": self.entry_id, "launch": self.launch, **row},
                          ensure_ascii=False) + "\n"
        with self._lock, contextlib.suppress(OSError):
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | file_lock.NOFOLLOW
                         | file_lock.CLOEXEC, 0o644)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)


# Returns: The rows of the browser record at ``path`` (oldest first; [] when none).
def rows(path: Path) -> list[dict]:
    out = []
    with contextlib.suppress(OSError):
        for ln in Path(path).read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                r = json.loads(ln)
                if isinstance(r, dict):
                    out.append(r)
    return out


# Returns: The pages the run whose folder is ``run_dir`` visited (each counted page row).
def pages_visited(run_dir: Path) -> int:
    return sum(1 for r in rows(Path(run_dir) / RECORD)
               if r.get("kind") == "page" and r.get("status") == "opened")


# Returns: The files the run's browser downloaded, for the safety check's "downloaded this
#   run" rule: [{"path", "url", "sha256"}] (harness.runtime.risk_checker reads "path").
def downloads_of(run_dir: Path) -> list[dict]:
    return [{"path": str(r.get("path") or ""), "url": str(r.get("url") or ""),
             "sha256": str(r.get("sha256") or "")}
            for r in rows(Path(run_dir) / RECORD)
            if r.get("kind") == "download" and r.get("status") in ("completed", "handed_on")
            and r.get("path")]


# One entry connection to the relay: its WebSocket, its session on the browser target, and
# the sessions it opened since (each with the target it is attached to).
class _Client:

    def __init__(self, ws) -> None:
        self.ws = ws
        self.root = ""
        self.sessions: dict[str, str] = {}
        self._lock = threading.Lock()
        self.closed = False

    # Sends ``msg`` to the entry (ignored once it has gone).
    def send(self, msg: dict) -> None:
        if self.closed:
            return
        try:
            with self._lock:
                self.ws.send(json.dumps(msg))
        except Exception:  # noqa: BLE001 - a client that went away is dropped
            self.closed = True


# One browser for one entry run (see the module header).
# Inputs: ``browser`` the pinned Chrome Headless Shell (its folder is bound read-only);
#   ``record`` the run's browser.jsonl (None for none); ``downloads`` the folder downloads
#   land in (made here, bound writable); ``uploads`` folders a page may be given files from
#   (bound read-only at the same paths); ``max_pages`` the pages it may still visit;
#   ``on_event`` is called with {"event": "browser_approval", ...} and {"event":
#   "browser_limit", ...}; ``local`` the local-only rule (default harness.paths.local_only);
#   ``parent`` where its private folder is made (default /tmp).
class BrowserService:

    def __init__(self, browser: Path, *, record: Path | None, downloads: Path,
                 uploads: tuple[Path, ...] = (), max_pages: int = PAGE_LIMIT,
                 on_event=None, entry_id: str = "", local: bool | None = None,
                 parent: Path | None = None, profile: Path | None = None) -> None:
        if local is None:
            from harness.paths import local_only

            local = local_only()
        self.browser = Path(browser)
        self.local = bool(local)
        self.downloads = Path(downloads)
        self.uploads = tuple(Path(u) for u in uploads)
        # A profile it keeps across launches (its user_data_dir), or None for a fresh one in
        # its jail's own /tmp; held by this launch alone while it runs (``_profile_lock``).
        self.profile = Path(os.path.realpath(profile)) if profile is not None else None
        self._profile_lock: int = -1
        self.max_pages = max(0, min(int(max_pages), MAX_PAGE_LIMIT))
        self.on_event = on_event or (lambda _e: None)
        self.launch = uuid.uuid4().hex[:12]
        self.record = Record(record, entry_id=entry_id, launch=self.launch)
        # Its real path: a Seatbelt policy names real paths, and Chrome resolves its profile
        # (macOS's /tmp is a link to /private/tmp). On Windows a short folder of this user's
        # own (its socket's path is at most 107 bytes), which no other user may open.
        if WIN:
            from harness.platform.windows import windows_jail

            parent = windows_jail.scratch_root()
            parent.mkdir(parents=True, exist_ok=True)
        self.dir = Path(os.path.realpath(tempfile.mkdtemp(prefix="hb-" if WIN else
                                                          "haskap-browser-",
                                                          dir=str(parent or "/tmp"))))
        os.chmod(self.dir, 0o700)
        if WIN:
            from harness.platform.windows import windows_sandbox

            windows_sandbox.make_owner_only(str(self.dir))
        # Windows: the browser's jail (windows_jail.WinJail), its launcher being ``proc``.
        self._jail = None
        self.socket = self.dir / "cdp.sock"
        self.endpoint = uuid.uuid4().hex
        # macOS: the loopback port the relay serves the entry on (``address``), and the
        # browser's polled memory and process limit.
        self.port = 0
        self.limit = None
        self.mark = ""
        self.limit_result: dict = {}
        self._gate_relay = None
        self.gate_url = ""
        # macOS: the process the entry's jail leads (``owned_by``), the only tree whose
        # connections the relay's loopback port serves (``_peer_ok``); loopback is the whole
        # Mac's, so any other program, of any user, could otherwise read the endpoint from
        # /json/version and drive the browser. ``_open`` (``open_to_this_mac``) skips the check.
        self.owner: int | None = None
        self._owned = threading.Event()
        self._open = False
        self._verify = None
        self.visits = 0
        self.stopped_why = ""
        self.gate = None
        self.proc: subprocess.Popen | None = None
        self._to = self._from = -1
        self._lock = threading.Lock()
        self._wlock = threading.Lock()
        self._next = 0
        self._waiting: dict[int, dict] = {}
        self._own: dict[str, dict] = {}            # the relay's sessions: {sid: targetInfo}
        self._targets: dict[str, dict] = {}        # every target: {targetId: targetInfo}
        self._guards: set[tuple[str, int]] = set()  # (targetId, contextId) of its own world
        self._guard_ids: set[str] = set()          # their uniqueIds
        self._counted: set[str] = set()            # network ids of the pages counted
        self._framed: set[str] = set()             # network ids of frames recorded
        self._answered: set[str] = set()
        self._downloads: dict[str, dict] = {}
        self._approvals: dict[str, dict] = {}
        self._passes: dict[tuple[str, str], float] = {}  # (action, origin): until when
        self._clients: set[_Client] = set()
        self._server = None
        self._tail: list[bytes] = []
        self._closed = threading.Event()
        self.version: dict = {}

    # ------------------------------------------------------------------ the entry's side

    # Returns: The bubblewrap argument groups that give an entry's jail this browser: its
    #   socket and the forwarder that serves it on loopback (with ``helper``, the forwarder's
    #   native form, bound beside it: wrap). Linux only.
    def mounts(self, helper: str | None = None) -> tuple[tuple[str, ...], ...]:
        from harness.entries.broker import FORWARDER

        if MAC:
            raise BrowserError("a Mac jail reaches the relay at its loopback address, not a "
                               "bound socket")
        if WIN:
            # Served on the entry's loopback by a forwarder in its own container, at CDP_PORT's
            # stand-in (windows_jail.SERVE_MOUNT); nothing is bound in.
            from harness.platform.windows.windows_jail import SERVE_MOUNT

            return ((SERVE_MOUNT, str(self.socket), str(CDP_PORT)),)
        if helper:
            from harness.runtime import jail

            return (("--bind", str(self.socket), CDP_INSIDE),
                    ("--ro-bind", str(FORWARDER), f"{jail.RELAY_DIR}/{FORWARDER.name}"),
                    ("--ro-bind", helper, helper))
        return (("--bind", str(self.socket), CDP_INSIDE),
                ("--ro-bind", str(FORWARDER), FORWARD_INSIDE))

    # Returns: The entry's command ``argv`` started behind the forwarder to the relay, by the
    #   system ``python`` (or ``helper``, its native form, adapters/_shared/injail/helper_bin.py,
    #   with the forwarder bound under its own name); on a Mac ``argv`` itself (the relay is
    #   reached at ``address``), and on Windows too (its forwarder is the jail's own: ``mounts``).
    @staticmethod
    def wrap(argv: list[str], python: str, helper: str | None = None) -> list[str]:
        if MAC or WIN:
            return list(argv)
        if helper:
            from harness.entries.broker import FORWARDER
            from harness.runtime import jail

            return [helper, f"{jail.RELAY_DIR}/{FORWARDER.name}", str(CDP_PORT), CDP_INSIDE,
                    "--", *argv]
        return [python, "-I", FORWARD_INSIDE, str(CDP_PORT), CDP_INSIDE, "--", *argv]

    # Returns: What points the entry's CDP client at the relay (on a Mac its loopback port,
    #   known once started).
    def env(self) -> dict[str, str]:
        return {CDP_ENV: f"http://127.0.0.1:{self.port if MAC else CDP_PORT}"}

    # Returns: macOS: the relay's endpoint as "127.0.0.1:PORT", the one more loopback endpoint
    #   the entry's Seatbelt policy must allow (macos_seatbelt.profile ``indexes``/``app``);
    #   "" before it is started and on Linux.
    def address(self) -> str:
        return f"127.0.0.1:{self.port}" if MAC and self.port else ""

    # macOS: the jail this relay serves, by the pid its command leads: its connections only,
    # from now on (as macos_jail.LoopbackRelay.owned_by for its way out).
    def owned_by(self, pid: int) -> None:
        self.owner = int(pid)
        self._owned.set()

    # macOS: serves any connection from this Mac's loopback, for a caller that starts the jail
    # itself (harness.entries.broker.command), where no process of it can be recognised.
    def open_to_this_mac(self) -> None:
        self._open = True
        self._owned.set()

    # Returns: Whether the connection from loopback port ``peer`` is held by a process of the
    #   jail the relay serves (``owned_by``, waited for as LoopbackRelay.OWNER_WAIT), read
    #   from libproc (macos_jail.peer_in_jail); a reading that fails is tried again, then the
    #   connection is refused.
    def _peer_ok(self, peer: int) -> bool:
        from harness.platform.macos import macos_jail

        if self._open:
            return True
        if self.owner is None and not self._owned.wait(macos_jail.LoopbackRelay.OWNER_WAIT):
            return False
        if self._open:
            return True
        verify = self._verify or macos_jail.peer_in_jail
        for attempt in range(3):
            if attempt:
                time.sleep(0.02)
            with contextlib.suppress(Exception):
                if verify(self.owner, int(peer), self.port):
                    return True
        return False

    # ------------------------------------------------------------------ starting and stopping

    # Starts the browser's way out, the browser in its jail and the relay's endpoint, and sets
    # the browser up (targets watched, every page and frame attached before it runs, page
    # loads intercepted, downloads to the run's folder).
    # Errors: BrowserError (everything stopped) when the browser does not start or answer.
    def start(self) -> BrowserService:
        from harness.runtime.browser_gate import BrowserGate

        try:
            if not (self.browser.is_file() and os.access(self.browser, os.X_OK)):
                raise BrowserError(f"the pinned browser is not at {self.browser}")
            self.downloads.mkdir(parents=True, exist_ok=True)
            self._hold_profile()
            if MAC:
                self._start_mac(BrowserGate)
                return self
            if WIN:
                self._start_windows(BrowserGate)
                return self
            self.gate = BrowserGate(local=self.local, parent=self.dir)
            from harness.runtime import memory_limit

            why = memory_limit.problem()
            if why:
                raise BrowserError(f"the browser runs with a memory limit, and {why}")
            held = memory_limit.argv(MEMORY_MB, memory_limit.unit_name(
                f"browser-{self.record.entry_id or 'entry'}"), TASKS_MAX)
            to_r, self._to = os.pipe()
            self._from, from_w = os.pipe()
            try:
                self.proc = subprocess.Popen(
                    [*held, *self.argv()], stdin=to_r, stdout=from_w, stderr=subprocess.PIPE,
                    env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", **memory_limit.bus_env()},
                    start_new_session=True, preexec_fn=no_core.off)  # noqa: PLW1509 - see no_core
            finally:
                os.close(to_r)
                os.close(from_w)
            threading.Thread(target=self._read, daemon=True, name="browser-relay").start()
            threading.Thread(target=self._drain, daemon=True).start()
            got = self._call("Browser.getVersion", timeout=START_TIMEOUT)
            if "result" not in got:
                raise BrowserError("the browser did not answer: " + self.tail())
            self.version = got["result"]
            self._setup()
            self._serve()
        except BaseException as exc:
            self.close()
            if isinstance(exc, BrowserError):
                raise
            raise BrowserError(f"the browser could not be started: {exc}") from exc
        return self

    # Holds the kept profile for this launch alone (one Chrome at a time writes a profile).
    # Errors: BrowserError while another launch holds it.
    def _hold_profile(self) -> None:
        if self.profile is None:
            return
        from harness.runtime import file_lock

        self.profile.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.profile.parent / f".{self.profile.name}.lock",
                     os.O_RDWR | os.O_CREAT | file_lock.BINARY, 0o600)
        try:
            file_lock.flock(fd, file_lock.LOCK_EX | file_lock.LOCK_NB)
        except OSError:
            os.close(fd)
            raise BrowserError(f"its browser profile {self.profile.name!r} is in use by "
                               "another run") from None
        self._profile_lock = fd

    # macOS's start (see the module header): the browser checked to be the verified Chrome, the
    # Chrome policy's controls passed, its gate on loopback, the browser under sandbox-exec held
    # to its polled limit, then set up and served as on Linux. Called inside start's handler.
    def _start_mac(self, gate_class) -> None:
        from harness.runtime import confine_check, memory_limit

        if Path(os.path.realpath(self.browser)) != Path(os.path.realpath(mac_browser())):
            raise BrowserError("on a Mac the relay's browser is the signature-verified Google "
                               "Chrome only")
        why = memory_limit.polled_problem()
        if why:
            raise BrowserError(f"the browser runs with a memory limit, and {why}")
        found = confine_check.chrome_problems()
        if found:
            raise BrowserError("the browser cannot be confined on this Mac: " + "; ".join(found))
        from harness.platform.macos.macos_jail import LoopbackRelay

        # Outside the browser's writable folder, so it cannot replace the socket.
        self.gate = gate_class(local=self.local)
        # The gate's Unix socket on a loopback port of its own (the browser's one endpoint).
        self._gate_relay = LoopbackRelay(self.gate.path, port=0)
        self.gate_url = f"http://127.0.0.1:{self._gate_relay.port}"
        to_r, self._to = os.pipe()
        self._from, from_w = os.pipe()
        try:
            argv = self.mac_argv()
            tmp = str(self.mac_scratch())
            # A fixed environment (mac_env): nothing of this process's is inherited.
            self.proc = subprocess.Popen(
                argv, stdin=to_r, stdout=from_w, stderr=subprocess.PIPE,
                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": tmp, "TMPDIR": tmp,
                     "TMP": tmp, "TEMP": tmp}, cwd=tmp, start_new_session=True,
                preexec_fn=no_core.off)  # noqa: PLW1509 - see no_core
        finally:
            os.close(to_r)
            os.close(from_w)

        def over(why: str) -> None:
            self.stopped_why = self.stopped_why or why
            self.on_event({"event": "browser_limit", "why": why})

        self.limit = memory_limit.PolledLimit(self.proc.pid, MEMORY_MB, tasks_max=TASKS_MAX,
                                              on_exceeded=over, mark=self.mark).start()
        threading.Thread(target=self._read, daemon=True, name="browser-relay").start()
        threading.Thread(target=self._drain, daemon=True).start()
        got = self._call("Browser.getVersion", timeout=START_TIMEOUT)
        if "result" not in got:
            raise BrowserError("the browser did not answer: " + self.tail())
        self.version = got["result"]
        self._setup()
        self._serve()

    # Windows' start (see the module header): its gate, the pipes of its control channel, the
    # browser in its jail started by Haskap's launcher with those pipes' handles (and no other
    # of this process's), then set up and served as on Linux. Called inside start's handler.
    def _start_windows(self, gate_class) -> None:
        import msvcrt

        from harness.platform.windows import windows_jail
        from harness.runtime.run_env import subprocess_env

        why = windows_jail.problem()
        if why:
            raise BrowserError(f"the browser runs in a sandbox of its own, and {why}")
        self.gate = gate_class(local=self.local, parent=self.dir)
        to_r, self._to = os.pipe()
        self._from, from_w = os.pipe()
        try:
            read, write = msvcrt.get_osfhandle(to_r), msvcrt.get_osfhandle(from_w)
            for h in (read, write):
                os.set_handle_inheritable(h, True)
            self._jail = made = self.win_jail(read, write)
            info = subprocess.STARTUPINFO()
            # Only these two of this process's handles (and its standard ones) are inherited.
            info.lpAttributeList = {"handle_list": [read, write]}
            # The launcher's environment: Windows' own names and its temp folders, from the
            # credential-stripped one (it gives the browser its own inside the jail).
            keep = {"SYSTEMROOT", "WINDIR", "LOCALAPPDATA", "TEMP", "TMP"}
            self.proc = subprocess.Popen(
                made.argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, startupinfo=info, close_fds=True,
                env={k: v for k, v in subprocess_env().items() if k.upper() in keep},
                creationflags=subprocess.CREATE_NO_WINDOW)
        finally:
            os.close(to_r)
            os.close(from_w)
        threading.Thread(target=self._read, daemon=True, name="browser-relay").start()
        threading.Thread(target=self._drain, daemon=True).start()
        # Its launcher makes its jail behind every other launch on this PC (one lock for every
        # access-list change): waited for while the launcher runs, up to WIN_START_TIMEOUT.
        done, got = threading.Event(), {}

        def then(msg: dict) -> None:
            got.update(msg)
            done.set()

        self._send("Browser.getVersion", then=then)
        deadline = time.monotonic() + WIN_START_TIMEOUT
        while not done.wait(0.25):
            if self.proc.poll() is not None or time.monotonic() > deadline:
                break
        if "result" not in got:
            raise BrowserError("the browser did not answer: " + self.tail())
        self.version = got["result"]
        self._setup()
        self._serve()

    # Returns: Windows: the browser's jail (windows_jail.build, its plan written): no network
    #   but its way out (the gate, behind a forwarder in its container), its own folder and the
    #   upload folders readable, the downloads folder and a kept profile writable, its job held
    #   to MEMORY_MB and TASKS_MAX processes; Chrome given the pipe handles ``read`` and
    #   ``write`` (inherited through the launcher: the plan's "inherit") and nothing else of
    #   this process's environment.
    def win_jail(self, read: int, write: int):
        from harness.entries.broker import FORWARDER, PROXY_INSIDE
        from harness.platform.windows import windows_jail
        from harness.runtime import jail

        mounts = [jail.ro(self.browser.parent), jail.rw(self.downloads),
                  *(jail.ro(u) for u in self.uploads),
                  *((jail.rw(self.profile),) if self.profile else ())]
        forward = jail.Forward(socket=self.gate.path, forwarder=FORWARDER, port=GATE_PORT,
                               python=sys.executable, inside=PROXY_INSIDE)
        made = windows_jail.build(
            jail.JailSpec(chdir=Path("/tmp"), mounts=tuple(mounts), forward=forward),
            [str(self.browser), *win_flags(read, write, self.profile)],
            memory_mb=MEMORY_MB, max_processes=TASKS_MAX)
        made.plan["inherit"] = [int(read), int(write)]
        made.write_plan(None)
        return made

    # Returns: macOS: the browser's own temporary folder (made), its HOME, TMPDIR and working
    #   directory, as the Mac's other confined tools have theirs (confine.environment and cwd in
    #   their scratch folder). A working directory outside
    #   every grant makes the shell fail getcwd ("cannot access parent directories").
    def mac_scratch(self) -> Path:
        scratch = self.dir / "t"
        scratch.mkdir(mode=0o700, exist_ok=True)
        return scratch

    # Returns: macOS: the environment the browser's supervisor is started with: PATH and LANG,
    #   and HOME, TMPDIR, TMP and TEMP in its own temporary folder (confine.environment); the
    #   supervisor passes only these on (confine.untrusted_environment).
    def mac_env(self) -> dict[str, str]:
        tmp = str(self.mac_scratch())
        return {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": tmp, "TMPDIR": tmp,
                "TMP": tmp, "TEMP": tmp}

    # Returns: macOS: the browser's confined command (macos_seatbelt.command, run directly by
    #   this unconfined supervisor): deny default with the Chrome grants, writable only its
    #   private folder (profile and MAC_CHROMIUM_TMPDIR) and the downloads folder, readable the
    #   Chrome app and the upload folders, Haskap's secrets denied, no network but its gate's
    #   loopback port; the control channel on its stdin and stdout as Chrome's pipe.
    def mac_argv(self) -> list[str]:
        from harness.platform.macos import macos_seatbelt
        from harness.runtime import host_view, sandbox

        apps = host_view.mac_chrome()
        if not apps:
            raise BrowserError("the browser relay needs Google Chrome on this Mac, one that "
                               "passes its signature checks")
        scratch = self.mac_scratch()
        profile = self.profile or self.dir / "profile"
        # Made before Chrome starts: Chrome resolves --user-data-dir to an absolute real path
        # and, when it cannot, falls back to its default user data folder under HOME, which no
        # grant covers ("Failed to get the path for 1001", chrome::DIR_USER_DATA).
        profile.mkdir(mode=0o700, exist_ok=True)
        inner = ["/usr/bin/env", f"MAC_CHROMIUM_TMPDIR={scratch}", "/bin/sh", "-c",
                 'exec "$0" "$@" 3<&0 4>&1 </dev/null >/dev/null', str(self.browser),
                 *mac_flags(profile, self.gate_url)]
        writable = [self.dir, self.downloads, *((self.profile,) if self.profile else ())]
        # Its policy's mark: the limit counts, and its supervisor ends, every Chrome process,
        # also one spawned out of its process group (macos_seatbelt.mark_rules).
        self.mark = macos_seatbelt.new_mark()
        return macos_seatbelt.command(
            inner, writable, readable=[*apps, *self.uploads], net="registries",
            proxy=self.gate_url, parent=os.getpid(), denied=sandbox.secret_paths(),
            chrome=True, mark=self.mark)

    # Returns: The browser's jail command: no network but its way out (the gate, behind the
    #   forwarder), its folder read-only, the downloads folder writable and the upload folders
    #   read-only at their own paths, the control channel on its stdin and stdout as Chrome's
    #   pipe (descriptors 3 and 4).
    def argv(self) -> list[str]:
        from harness.entries.broker import FORWARDER, PROXY_INSIDE, _system_python
        from harness.runtime import jail

        mounts = [jail.ro(self.browser.parent), jail.rw(self.downloads),
                  *(jail.ro(u) for u in self.uploads),
                  *((jail.rw(self.profile),) if self.profile else ())]
        from adapters._shared.injail import helper_bin

        # (Its way out natively where the binary is chosen for the forwarder.)
        forward = jail.Forward(socket=self.gate.path, forwarder=FORWARDER, port=GATE_PORT,
                               python=_system_python(), inside=PROXY_INSIDE,
                               helper=helper_bin.binary(FORWARDER))
        flags = CHROME_FLAGS if self.profile is None else tuple(
            f"--user-data-dir={self.profile}" if f.startswith("--user-data-dir=") else f
            for f in CHROME_FLAGS)
        inner = ["/bin/sh", "-c", 'exec "$0" "$@" 3<&0 4>&1 </dev/null >/dev/null',
                 str(self.browser), *flags]
        return jail.argv(jail.JailSpec(chdir=Path("/"), mounts=tuple(mounts), forward=forward),
                         inner, missing=BrowserError(
                             "bubblewrap (bwrap) is not installed, so the browser cannot be "
                             "kept in a sandbox of its own"))

    # Returns: The last of what the browser printed.
    def tail(self) -> str:
        return b"".join(self._tail).decode("utf-8", "replace").strip()[-800:] or "no answer"

    def _drain(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        for line in self.proc.stderr:
            self._tail.append(line)
            del self._tail[:-20]

    # Holds (True) or releases (False) the browser's way out while its entry is paused.
    def hold(self, on: bool) -> None:
        if self.gate is not None:
            (self.gate.held.set if on else self.gate.held.clear)()

    # Stops the endpoint, the browser and its way out, and removes the private folder; every
    # approval still waiting is refused (nothing it held is sent).
    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        for aid in list(self._approvals):
            with contextlib.suppress(Exception):
                self.answer(aid, False, by="the run ended")
        if self._server is not None:
            with contextlib.suppress(Exception):
                self._server.shutdown()
        for c in list(self._clients):
            with contextlib.suppress(Exception):
                c.ws.close()
        p = self.proc
        if p is not None and p.poll() is None and self.profile is not None:
            # A kept profile: the browser closes itself first, writing what it holds
            # (cookies, storage) to the profile, as when its window is closed.
            with contextlib.suppress(Exception):
                self._call("Browser.close", timeout=STOP_GRACE)
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(timeout=STOP_GRACE)
        if WIN and p is not None and self._jail is not None:
            # Its whole job ended (every Chrome process and its forwarder); the launcher then
            # takes its grants off and deletes its container, and its folder goes after it.
            self._end_windows(p, self._jail)
            p = None
        if p is not None and p.poll() is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(p.pid, 15)
            try:
                p.wait(timeout=STOP_GRACE)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(p.pid, 9)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    p.wait(timeout=STOP_GRACE)
        if self.limit is not None:
            # macOS: whatever of the browser's process group outlived its supervisor.
            with contextlib.suppress(Exception):
                self.limit.end()
            self.limit_result = self.limit.stop()
        for fd in (self._to, self._from):
            if fd >= 0:
                with contextlib.suppress(OSError):
                    os.close(fd)
        self._to = self._from = -1
        if self._gate_relay is not None:
            self._gate_relay.close()
        if self.gate is not None:
            self.gate.close()

        file_lock.rmtree(self.dir, ignore_errors=True)
        if self._profile_lock >= 0:
            with contextlib.suppress(OSError):
                os.close(self._profile_lock)
            self._profile_lock = -1

    # Windows: ends every process of the browser's job, then lets its launcher undo its jail
    # (its grants and container: windows_launch.run's end), on a thread, its private folder
    # removed after it. A launcher that is itself ended leaves its ledger, which the next
    # sweep undoes (windows_jail.sweep).
    @staticmethod
    def _end_windows(p: subprocess.Popen, made) -> None:
        from harness.platform.windows import windows_sandbox

        with contextlib.suppress(OSError):
            windows_sandbox.job_signal(made.job_name, "kill")

        def after() -> None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                p.wait(timeout=1800)
            if p.poll() is not None:
                made.close()

        t = threading.Thread(target=after, daemon=True, name="browser-jail-end")
        t.start()
        t.join(STOP_GRACE)

    # ------------------------------------------------------------------ the browser's side

    # Sends one message to the browser.
    def _write(self, msg: dict) -> None:
        data = json.dumps(msg).encode("utf-8") + b"\0"
        with self._wlock:
            if self._to < 0:
                raise BrowserError("the browser is closed")
            view = memoryview(data)
            while view:
                n = os.write(self._to, view)
                view = view[n:]

    # Sends the relay's own command, its answer given to ``then`` (or ignored).
    def _send(self, method: str, params: dict | None = None, session: str = "",
              then=None) -> None:
        with self._lock:
            self._next += 1
            n = self._next
            self._waiting[n] = {"own": True, "then": then}
        msg = {"id": n, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        with contextlib.suppress(BrowserError, OSError):
            self._write(msg)

    # Returns: The browser's answer to the relay's own command (waits; never from the reader).
    def _call(self, method: str, params: dict | None = None, session: str = "",
              timeout: float = CALL_TIMEOUT) -> dict:
        done, box = threading.Event(), {}

        def then(msg: dict) -> None:
            box.update(msg)
            done.set()

        self._send(method, params, session, then)
        done.wait(timeout)
        return box

    # Reads the browser's messages (each ended by a NUL) until it closes.
    def _read(self) -> None:
        buf = b""
        while True:
            try:
                data = os.read(self._from, 1 << 20)
            except OSError:
                break
            if not data:
                break
            buf += data
            while b"\0" in buf:
                raw, _, buf = buf.partition(b"\0")
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                try:
                    self._dispatch(msg)
                except Exception:  # noqa: BLE001, S112 - one bad message never ends the relay
                    continue
        for c in list(self._clients):
            with contextlib.suppress(Exception):
                c.ws.close()

    # Sets the browser up (see start).
    def _setup(self) -> None:
        for method, params in (
                ("Target.setDiscoverTargets", {"discover": True}),
                ("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True,
                                          "flatten": True}),
                ("Fetch.enable", {"patterns": [
                    {"urlPattern": "*", "resourceType": "Document", "requestStage": "Request"},
                    {"urlPattern": "*", "resourceType": "Document", "requestStage": "Response"},
                    {"urlPattern": "*", "resourceType": "XHR", "requestStage": "Request"},
                    {"urlPattern": "*", "resourceType": "Fetch", "requestStage": "Request"},
                    {"urlPattern": "*", "resourceType": "Ping", "requestStage": "Request"},
                    {"urlPattern": "*", "resourceType": "Other", "requestStage": "Request"}]}),
                ("Browser.setDownloadBehavior", self._download_setting(
                    {"behavior": "allowAndName", "eventsEnabled": True}))):
            got = self._call(method, params)
            if "result" not in got:
                raise BrowserError(f"the browser refused {method}: "
                                   f"{(got.get('error') or {}).get('message') or self.tail()}")

    # Returns: A download setting held to the run's folder: "deny" kept, anything else
    #   saved by guid in the downloads folder.
    def _download_setting(self, params: dict) -> dict:
        out = {k: v for k, v in (params or {}).items() if k in ("eventsEnabled",
                                                                "browserContextId")}
        if (params or {}).get("behavior") == "deny":
            return {**out, "behavior": "deny"}
        return {**out, "behavior": "allowAndName", "downloadPath": str(self.downloads)}

    # One message from the browser: an answer (to the relay or an entry), or an event (the
    # relay's own, or an entry's session's).
    def _dispatch(self, msg: dict) -> None:
        if "id" in msg:
            with self._lock:
                w = self._waiting.pop(msg["id"], None)
            if w is None:
                return
            if w.get("own"):
                if w.get("then") is not None:
                    w["then"](msg)
                return
            self._answer_client(w, msg)
            return
        sid = msg.get("sessionId") or ""
        if not sid or sid in self._own:
            self._own_event(sid, msg.get("method") or "", msg.get("params") or {})
            return
        for c in list(self._clients):
            if sid == c.root or sid in c.sessions:
                self._client_event(c, sid, msg)
                return

    # ------------------------------------------------------------------ the relay's events

    def _own_event(self, sid: str, method: str, p: dict) -> None:
        if method in ("Target.targetCreated", "Target.targetInfoChanged"):
            info = p.get("targetInfo") or {}
            if info.get("targetId"):
                self._targets[info["targetId"]] = info
        elif method == "Target.targetDestroyed":
            self._targets.pop(p.get("targetId") or "", None)
        elif method == "Target.attachedToTarget":
            self._attached(p)
        elif method == "Target.detachedFromTarget":
            self._own.pop(p.get("sessionId") or "", None)
        elif method == "Fetch.requestPaused" and not sid:
            self._paused(p)
        elif method == "Runtime.executionContextCreated" and sid:
            ctx = p.get("context") or {}
            if ctx.get("name") == WORLD:
                target = (self._own.get(sid) or {}).get("targetId", "")
                self._guards.add((target, int(ctx.get("id") or 0)))
                if ctx.get("uniqueId"):
                    self._guard_ids.add(str(ctx["uniqueId"]))
        elif method == "Runtime.bindingCalled" and sid and p.get("name") == BINDING:
            self._asked_in_page(sid, p)
        elif method == "Browser.downloadWillBegin":
            self._download_began(p)
        elif method == "Browser.downloadProgress":
            self._download_progress(p)

    # A page, frame or worker the relay attached to (waiting for it): a page or frame is given
    # the relay's world before it runs, and its own frames are attached the same way; then it
    # runs.
    def _attached(self, p: dict) -> None:
        sid = str(p.get("sessionId") or "")
        info = p.get("targetInfo") or {}
        # A session on the browser target is an entry connection's own (_client), never the
        # relay's.
        if not sid or info.get("type") == "browser":
            return
        self._own[sid] = info
        if info.get("targetId"):
            self._targets.setdefault(info["targetId"], info)
        if info.get("type") in ("page", "iframe"):
            source = GUARD_JS.read_text(encoding="utf-8")
            self._send("Runtime.addBinding", {"name": BINDING, "executionContextName": WORLD},
                       sid)
            self._send("Runtime.enable", {}, sid)
            # The page's scripts to evaluate on a new document run only with its Page domain
            # on, in this session.
            self._send("Page.enable", {}, sid)
            self._send("Page.addScriptToEvaluateOnNewDocument",
                       {"source": source, "worldName": WORLD, "runImmediately": True}, sid)
            self._send("Target.setAutoAttach", {"autoAttach": True,
                                                "waitForDebuggerOnStart": True,
                                                "flatten": True}, sid)
        self._send("Runtime.runIfWaitingForDebugger", {}, sid)

    # A request the browser paused (Fetch, the browser target): a document's load is checked,
    # counted when it is a tab's page, and recorded; a request that would log in, pay or buy
    # is held for the person's approval; the rest go on.
    def _paused(self, p: dict) -> None:
        rid = str(p.get("requestId") or "")
        req = p.get("request") or {}
        url = str(req.get("url") or "")[:4000]
        kind = str(p.get("resourceType") or "")
        net = str(p.get("networkId") or rid)
        if "responseStatusCode" in p or "responseErrorReason" in p:
            if kind == "Document" and net in self._counted and net not in self._answered:
                self._answered.add(net)
                self.record.add({"kind": "page", "status": "answered", "url": url,
                                 "request": net,
                                 "http_status": int(p.get("responseStatusCode") or 0),
                                 **({"error": str(p["responseErrorReason"])}
                                    if p.get("responseErrorReason") else {})})
            self._send("Fetch.continueResponse", {"requestId": rid}, then=lambda m: (
                self._send("Fetch.continueRequest", {"requestId": rid})
                if "error" in m else None))
            return
        if kind == "Document":
            frame = str(p.get("frameId") or "")
            page = (self._targets.get(frame) or {}).get("type") == "page"
            what = "page" if page else "frame"
            why = url_refusal(url, local=self.local)
            if why:
                self.record.add({"kind": what, "status": "refused", "url": url, "why": why})
                return self._send("Fetch.failRequest", {"requestId": rid,
                                                        "errorReason": "BlockedByClient"})
            if page and net not in self._counted:
                if self.visits >= self.max_pages:
                    why = (f"the run's page-visit limit is reached ({self.max_pages} of "
                           f"{self.max_pages}); this page was not opened and the run is stopped")
                    self.record.add({"kind": "page", "status": "refused", "url": url,
                                     "why": why, "limit": self.max_pages})
                    self._send("Fetch.failRequest", {"requestId": rid,
                                                     "errorReason": "BlockedByClient"})
                    if not self.stopped_why:
                        self.stopped_why = why
                        self.on_event({"event": "browser_limit", "why": why,
                                       "limit": self.max_pages})
                    return
                self.visits += 1
                self._counted.add(net)
                self.record.add({"kind": "page", "status": "opened", "url": url, "request": net,
                                 "n": self.visits, "limit": self.max_pages})
            elif not page and net not in self._framed:
                self._framed.add(net)
                self.record.add({"kind": "frame", "status": "opened", "url": url, "request": net})
        action = sensitive_request(str(req.get("method") or "GET"), url, _body(req),
                                   _content_type(req))
        if action and time.monotonic() > self._passes.get((action, _origin(url)), 0.0):
            return self._ask({"type": "request", "requestId": rid}, action, url,
                             f"{str(req.get('method') or '').upper()} {url}"[:300], url)
        self._send("Fetch.continueRequest", {"requestId": rid})

    # An action the page's guard held (its world's binding): asked of the person.
    def _asked_in_page(self, sid: str, p: dict) -> None:
        try:
            doc = json.loads(str(p.get("payload") or "{}"))
        except ValueError:
            return
        if not isinstance(doc, dict) or doc.get("kind") not in ("login", "payment", "purchase"):
            return
        target = (self._own.get(sid) or {}).get("targetId", "")
        if (target, int(p.get("executionContextId") or 0)) not in self._guards:
            return
        self._ask({"type": "page", "session": sid, "context": int(p["executionContextId"]),
                   "guard": int(doc.get("id") or 0)}, str(doc["kind"]),
                  str(doc.get("url") or "")[:2000], str(doc.get("what") or "")[:300],
                  str(doc.get("target") or "")[:2000])

    # Holds ``held`` for the person's approval: recorded, and asked through ``on_event``.
    def _ask(self, held: dict, action: str, url: str, what: str, target: str) -> None:
        with self._lock:
            aid = f"b{len(self._approvals) + 1}-{uuid.uuid4().hex[:6]}"
            self._approvals[aid] = {**held, "action": action, "url": url,
                                    "origin": _origin(target or url)}
        row = {"kind": "approval", "status": "asked", "id": aid, "action": action,
               "url": url, "what": what, "target": target}
        self.record.add(row)
        self._picture(aid, str(held.get("session") or ""))
        self.on_event({"event": "browser_approval", **{k: v for k, v in row.items()
                                                       if k not in ("kind", "status")}})

    # Pictures what the page shows while approval ``aid`` waits (SCREEN_EVERY, for at most
    # SCREEN_FOR): a PNG written whole (a temporary file renamed over it, 0600, never through a
    # link) into the run's browser-screens folder. ``sid`` is the relay's session on the page
    # that asked, else its first page's.
    def _picture(self, aid: str, sid: str) -> None:
        if self.record.path is None:
            return
        folder = self.record.path.parent / SCREENS
        if not sid:
            sid = next((s for s, info in list(self._own.items()) if info.get("type") == "page"), "")
        if not sid or not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", aid):
            return

        def loop() -> None:
            end = time.monotonic() + SCREEN_FOR
            while not self._closed.is_set() and time.monotonic() < end:
                with self._lock:
                    if aid not in self._approvals:
                        return
                got = self._call("Page.captureScreenshot", {"format": "png"}, sid, timeout=10)
                data = (got.get("result") or {}).get("data") if isinstance(got, dict) else None
                if data:
                    with contextlib.suppress(OSError, ValueError):
                        folder.mkdir(mode=0o700, exist_ok=True)
                        if not folder.is_symlink():
                            tmp = folder / f".{aid}.png.tmp"
                            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC
                                         | file_lock.NOFOLLOW | file_lock.CLOEXEC, 0o600)
                            try:
                                os.write(fd, base64.b64decode(data))
                            finally:
                                os.close(fd)
                            file_lock.replace(tmp, folder / f"{aid}.png")
                self._closed.wait(SCREEN_EVERY)

        threading.Thread(target=loop, name=f"browser-screen-{aid}", daemon=True).start()

    # The person's answer to approval ``aid``: approved, what it held is sent on (a page's
    # action done again as it was asked; a held request continued), and that action's own
    # requests (the same kind, to the origin it was asked for) pass for APPROVED_FOR_S
    # seconds; refused, nothing is sent.
    # Returns: Whether there was such an approval waiting.
    def answer(self, aid: str, approved: bool, *, by: str = "owner") -> bool:
        with self._lock:
            held = self._approvals.pop(str(aid), None)
        if held is None:
            return False
        self.record.add({"kind": "approval", "status": "approved" if approved else "declined",
                         "id": aid, "action": held["action"], "url": held["url"], "by": by})
        if approved and held["origin"]:
            self._passes[(held["action"], held["origin"])] = time.monotonic() + APPROVED_FOR_S
        if held["type"] == "request":
            if approved:
                self._send("Fetch.continueRequest", {"requestId": held["requestId"]})
            else:
                self._send("Fetch.failRequest", {"requestId": held["requestId"],
                                                 "errorReason": "BlockedByClient"})
        else:
            self._send("Runtime.evaluate", {
                "expression": f"globalThis.__haskapGuardRelease({held['guard']}, "
                              f"{'true' if approved else 'false'})",
                "contextId": held["context"]}, held["session"])
        return True

    # Returns: The approvals still waiting: [{"id", "action", "url"}].
    def waiting(self) -> list[dict]:
        with self._lock:
            return [{"id": k, "action": v["action"], "url": v["url"]}
                    for k, v in self._approvals.items()]

    def _download_began(self, p: dict) -> None:
        guid = str(p.get("guid") or "")
        if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", guid):
            return
        url = str(p.get("url") or "")[:4000]
        self._downloads[guid] = {"url": url, "name": str(p.get("suggestedFilename") or "")[:200]}
        self.record.add({"kind": "download", "status": "started", "url": url, "guid": guid,
                         "name": self._downloads[guid]["name"]})

    def _download_progress(self, p: dict) -> None:
        guid = str(p.get("guid") or "")
        d = self._downloads.get(guid)
        if d is None or d.get("ended"):
            return
        state = str(p.get("state") or "")
        got = max(int(p.get("receivedBytes") or 0), int(p.get("totalBytes") or 0)
                  if state == "inProgress" else 0)
        if got > MAX_DOWNLOAD_BYTES:
            d["ended"] = True
            self._send("Browser.cancelDownload", {"guid": guid})
            self.record.add({"kind": "download", "status": "refused", "url": d["url"],
                             "guid": guid, "why": f"larger than {MAX_DOWNLOAD_BYTES} bytes"})
            with contextlib.suppress(OSError):
                (self.downloads / guid).unlink()
        elif state in ("completed", "canceled"):
            d["ended"] = True
            row = {"kind": "download", "status": state, "url": d["url"], "guid": guid,
                   "name": d["name"]}
            path = self.downloads / guid
            if state == "completed" and path.is_file() and not path.is_symlink():
                h = hashlib.sha256()
                with open(path, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        h.update(chunk)
                row.update(path=str(path), bytes=path.stat().st_size, sha256=h.hexdigest())
            self.record.add(row)

    # ------------------------------------------------------------------ the entry's messages

    # Serves the relay's endpoint on its socket: /json/version (and /json/list) over HTTP,
    # and the browser endpoint's WebSocket.
    def _serve(self) -> None:
        from websockets.datastructures import Headers
        from websockets.http11 import Response
        from websockets.sync.server import serve, unix_serve

        def http(connection, request):
            path = request.path.split("?", 1)[0].rstrip("/")
            if MAC and (request.headers.get("Origin") or request.headers.get("Host") not in (
                    f"127.0.0.1:{self.port}", f"localhost:{self.port}")):
                # On a loopback port a web page of any browser on this Mac could reach the
                # relay: a request with an Origin (every page's) or another Host (a
                # rebound name) is refused, as Chrome's own --remote-allow-origins does.
                return connection.respond(403, "refused\n")
            if MAC:
                # Loopback is every program's on this Mac, of every user: only the entry's
                # own jail is served (``_peer_ok``), as its way out's relay serves it alone.
                try:
                    peer = int(connection.remote_address[1])
                except (AttributeError, IndexError, TypeError, ValueError, OSError):
                    peer = 0
                if not peer or not self._peer_ok(peer):
                    return connection.respond(403, "refused: not the entry's sandbox\n")
            if path.startswith("/devtools/browser/"):
                if path != f"/devtools/browser/{self.endpoint}":
                    return connection.respond(404, "no such endpoint\n")
                return None
            if path in ("/json/version", "/json/list", "/json"):
                host = request.headers.get("Host") or f"127.0.0.1:{CDP_PORT}"
                doc = ({"Browser": self.version.get("product", ""), "Protocol-Version":
                        self.version.get("protocolVersion", "1.3"),
                        "User-Agent": self.version.get("userAgent", ""),
                        "V8-Version": self.version.get("jsVersion", ""),
                        "webSocketDebuggerUrl": f"ws://{host}/devtools/browser/{self.endpoint}"}
                       if path == "/json/version" else [])
                body = json.dumps(doc).encode("utf-8")
                return Response(200, "OK", Headers([("Content-Type", "application/json"),
                                                    ("Content-Length", str(len(body)))]), body)
            return connection.respond(404, "not found\n")

        if MAC:
            # A loopback port of its own (address), allowed to the entry's policy alone.
            self._server = serve(self._client, "127.0.0.1", 0, process_request=http,
                                 max_size=MAX_MESSAGE, compression=None)
            self.port = int(self._server.socket.getsockname()[1])
        elif WIN:
            # Winsock's Unix socket (Python names none on Windows), in this user's own folder;
            # the entry's container is granted it alone (windows_jail.SERVE_MOUNT).
            from harness.runtime import winsock_unix

            self._server = serve(self._client, sock=winsock_unix.unix_listen(str(self.socket)),
                                 unix=True, process_request=http, max_size=MAX_MESSAGE,
                                 compression=None)
        else:
            self._server = unix_serve(self._client, str(self.socket), process_request=http,
                                      max_size=MAX_MESSAGE, compression=None)
            os.chmod(self.socket, 0o600)
        threading.Thread(target=self._server.serve_forever, daemon=True,
                         name="browser-relay-endpoint").start()

    # Serves one entry connection: its own session on the browser target, then each of its
    # messages checked and sent on.
    def _client(self, ws) -> None:
        c = _Client(ws)
        got = self._call("Target.attachToBrowserTarget")
        c.root = str((got.get("result") or {}).get("sessionId") or "")
        if not c.root:
            with contextlib.suppress(Exception):
                ws.close()
            return
        with self._lock:
            self._clients.add(c)
        try:
            for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    self._from_client(c, msg)
        except Exception:  # noqa: BLE001, S110 - the connection ended
            pass
        finally:
            c.closed = True
            with self._lock:
                self._clients.discard(c)
            self._send("Target.detachFromTarget", {"sessionId": c.root})

    # One command from an entry: refused with why (answered at once, nothing sent), or sent on
    # in its own session, its parameters held to the run's places where they name one.
    def _from_client(self, c: _Client, msg: dict) -> None:
        cid = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        sid = str(msg.get("sessionId") or "")
        if sid and sid not in c.sessions:
            return c.send({"id": cid, "sessionId": sid, "error": {
                "code": -32001, "message": f"Session with given id not found: {sid}"}})
        why = self._refusal(c, sid, method, params)
        if why:
            self.record.add({"kind": "command", "status": "refused", "method": method[:100],
                             "why": why})
            out = {"id": cid, "error": {"code": -32000, "message": f"Haskap refused {method}: {why}"}}
            if sid:
                out["sessionId"] = sid
            return c.send(out)
        if method in ("Browser.setDownloadBehavior", "Page.setDownloadBehavior"):
            params = self._download_setting(params)
            method = "Browser.setDownloadBehavior"
        with self._lock:
            self._next += 1
            n = self._next
            self._waiting[n] = {"client": c, "id": cid, "method": method, "session": sid,
                                "params": params}
        out = {"id": n, "method": method, "params": params, "sessionId": sid or c.root}
        try:
            self._write(out)
        except (BrowserError, OSError):
            with self._lock:
                self._waiting.pop(n, None)
            c.send({"id": cid, "error": {"code": -32000, "message": "the browser is closed"}})

    # Returns: Whether ``path`` is a file a page may be given: absolute, and, links resolved,
    #   inside one of the run's upload folders (theirs resolved too).
    def _uploadable(self, path: str) -> bool:
        if not os.path.isabs(path):
            return False
        p = Path(os.path.realpath(path))
        return any(u == p or u in p.parents for u in (Path(os.path.realpath(r))
                                                      for r in self.uploads))

    # Returns: Why the entry's command may not be sent, or "".
    def _refusal(self, c: _Client, sid: str, method: str, params: dict) -> str:
        if method in REFUSED:
            return REFUSED[method]
        if method in _NAVIGATIONS:
            return navigation_refusal(str(params.get("url") or ""), local=self.local)
        if method == "Page.navigateToHistoryEntry":
            return ""
        if method == "DOM.setFileInputFiles":
            for f in params.get("files") or []:
                if not self._uploadable(str(f)):
                    return "a page is given files only from the run's own upload folders"
            return ""
        if method.startswith("Fetch.") or method in _INTERCEPTION:
            return "Haskap intercepts the browser's requests itself"
        if method == "Target.createBrowserContext" and (params.get("proxyServer")
                                                        or params.get("proxyBypassList")):
            return "the browser's way out is Haskap's; a context sets no proxy of its own"
        if method == "Input.dispatchDragEvent":
            for f in ((params.get("data") or {}).get("files") or []):
                if not self._uploadable(str(f)):
                    return "a page is given files only from the run's own upload folders"
            return ""
        if method in ("Page.createIsolatedWorld", "Page.addScriptToEvaluateOnNewDocument") \
                and params.get("worldName") == WORLD:
            return "that world is Haskap's own"
        if method == "Runtime.addBinding" and (params.get("executionContextName") == WORLD
                                               or params.get("name") == BINDING):
            return "that binding is Haskap's own"
        if method == "Target.detachFromTarget" and params.get("sessionId") and \
                params["sessionId"] not in c.sessions:
            return "that session is not this connection's"
        if method.startswith(("Runtime.", "Debugger.")):
            target = c.sessions.get(sid, "")
            for k in _CONTEXT_PARAMS:
                if k in params and (target, int(params.get(k) or 0)) in self._guards:
                    return "that context is Haskap's own"
            if str(params.get("uniqueContextId") or "") in self._guard_ids:
                return "that context is Haskap's own"
        return ""

    # The browser's answer to an entry's command, given back under the entry's own id (and
    # the session it was sent on, unless that was its session on the browser target).
    def _answer_client(self, w: dict, msg: dict) -> None:
        c: _Client = w["client"]
        out = {k: v for k, v in msg.items() if k not in ("id", "sessionId")}
        out["id"] = w["id"]
        if w["session"]:
            out["sessionId"] = w["session"]
        if w["method"] == "Target.attachToTarget":
            sid = str((msg.get("result") or {}).get("sessionId") or "")
            if sid:
                c.sessions[sid] = str(w["params"].get("targetId") or "")
        c.send(out)

    # An event of one of the entry's sessions, given to it (its session on the browser target
    # left out); the sessions its auto-attach opens are its own.
    def _client_event(self, c: _Client, sid: str, msg: dict) -> None:
        method = msg.get("method")
        p = msg.get("params") or {}
        if method == "Target.attachedToTarget" and p.get("sessionId"):
            c.sessions[str(p["sessionId"])] = str((p.get("targetInfo") or {}).get("targetId") or "")
        elif method == "Target.detachedFromTarget":
            c.sessions.pop(str(p.get("sessionId") or ""), None)
        out = dict(msg)
        if sid == c.root:
            out.pop("sessionId", None)
        c.send(out)
