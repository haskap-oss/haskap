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
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from harness.platform import native
from harness.record import jsonl
from harness.runtime import file_lock, no_core, sock_compat

# What passes between the entry and the browser is read and judged in Rust.
_NATIVE = native.part("browser_relay")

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


# Returns: "login", "payment", "purchase" or "" for a request the browser is about to send:
#   one that is not a GET, HEAD or OPTIONS whose body (read as its ``content_type`` says)
#   names a password field with a value (login) or a card field (payment), or that goes to a
#   checkout, order, payment or purchase address (purchase). A body that cannot be read, or
#   names too many fields to read, counts as a login.
def sensitive_request(method: str, url: str, body: str, content_type: str = "") -> str:
    return _NATIVE.sensitive_request(method, url, body, content_type)


# Returns: A paused request's Content-Type header ("" for none).
def _content_type(request: dict) -> str:
    return _NATIVE.content_type_of(json.dumps(request))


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
                          ensure_ascii=False)
        with self._lock, contextlib.suppress(OSError):
            jsonl.append_text(self.path, line, mode=0o644, flush=False)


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


# One entry connection to the relay: its WebSocket.
class _Client:

    def __init__(self, ws) -> None:
        self.ws = ws
        self._lock = threading.Lock()
        self.closed = False

    # Sends the message ``text`` to the entry (ignored once it has gone).
    def send(self, text: str) -> None:
        if self.closed:
            return
        try:
            with self._lock:
                self.ws.send(text)
        except Exception:  # noqa: BLE001 - a client that went away is dropped
            self.closed = True


# One browser for one entry run (see the module header).
# Inputs: ``browser`` the pinned Chrome Headless Shell (its folder is bound read-only);
#   ``record`` the run's browser.jsonl (None for none); ``downloads`` the folder downloads
#   land in (made here, bound writable); ``uploads`` folders a page may be given files from
#   (bound read-only at the same paths); ``max_pages`` the pages it may still visit;
#   ``on_event`` is called with {"event": "browser_approval", ...} and {"event":
#   "browser_limit", ...}; ``local`` the local-only rule (default harness.paths.local_only);
#   ``parent`` where its private folder is made (default /tmp); ``shared`` the folders a program of
#   some jail may be writing in meanwhile, whose places it is given are held (harness.runtime.jail.hold).
class BrowserService:

    def __init__(self, browser: Path, *, record: Path | None, downloads: Path,
                 uploads: tuple[Path, ...] = (), max_pages: int = PAGE_LIMIT,
                 on_event=None, entry_id: str = "", local: bool | None = None,
                 parent: Path | None = None, profile: Path | None = None,
                 shared: tuple[Path, ...] = ()) -> None:
        if local is None:
            from harness.paths import local_only

            local = local_only()
        self.browser = Path(browser)
        self.local = bool(local)
        self.downloads = Path(downloads)
        self.uploads = tuple(Path(u) for u in uploads)
        self.shared = tuple(Path(s) for s in shared)
        # A profile it keeps across launches (its user_data_dir), or None for a fresh one in
        # its jail's own /tmp; held by this launch alone while it runs (``_profile_lock``). Its real path as the
        # caller checked it, never looked up again: a run could have put a link there since.
        self.profile = Path(os.path.abspath(profile)) if profile is not None else None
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
        self.stopped_why = ""
        self.gate = None
        self.proc: subprocess.Popen | None = None
        self._to = self._from = -1
        self._wlock = threading.Lock()
        # What it knows of the browser and its entry's connections, and what each message comes to.
        self._relay = _NATIVE.Relay(
            GUARD_JS.read_text(encoding="utf-8"), json.dumps(str(self.downloads)), self.max_pages,
            MAX_DOWNLOAD_BYTES, APPROVED_FOR_S)
        # Who waits for the answer to a command of the relay's own, by its number.
        self._then: dict[int, Callable[[dict], None]] = {}
        self._clients: dict[int, _Client] = {}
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
        from harness.runtime import anchored, jail
        from harness.runtime.browser_gate import BrowserGate

        try:
            if not (self.browser.is_file() and os.access(self.browser, os.X_OK)):
                raise BrowserError(f"the pinned browser is not at {self.browser}")
            top = next((s for s in self.shared if s in self.downloads.parents), None)
            if top is None:
                self.downloads.mkdir(parents=True, exist_ok=True)
            else:
                # (A program of another jail may write there: no link on the way followed.)
                anchored.folder(top, self.downloads.relative_to(top).as_posix())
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
            layout = self.layout()
            to_r, self._to = os.pipe()
            self._from, from_w = os.pipe()
            try:
                self.proc = subprocess.Popen(
                    [*held, *self.argv(layout)], stdin=to_r, stdout=from_w, stderr=subprocess.PIPE,
                    env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", **memory_limit.bus_env()},
                    start_new_session=True, preexec_fn=no_core.off,  # noqa: PLW1509 - see no_core
                    pass_fds=jail.held_fds(layout))
            finally:
                jail.release(layout)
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
        from harness.runtime import anchored, file_lock

        try:
            anchored.folder(self.profile.parent, self.profile.name, mode=0o700)
            with anchored.parent_of(self.profile.parent, f".{self.profile.name}.lock") as (at, name):
                # (On Windows the folder is held, so its name leads to it.)
                where = {"path": name, "dir_fd": at} if os.open in os.supports_dir_fd else {
                    "path": self.profile.parent / name}
                fd = os.open(flags=os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                             | getattr(os, "O_NONBLOCK", 0) | file_lock.BINARY, mode=0o600, **where)
        except OSError as exc:
            raise BrowserError(f"its browser profile {self.profile.name!r} cannot be used: {exc}") from None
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

    # Returns: The browser's jail: no network but its way out (the gate, behind the
    #   forwarder), its folder read-only, the downloads folder writable and the upload folders
    #   read-only at their own paths, the control channel on its stdin and stdout as Chrome's
    #   pipe (descriptors 3 and 4: ``argv``); those places held, so none is changed for another
    #   while it starts (jail.hold: the caller releases them).
    # Errors: BrowserError for one that is a link out of the folders it may be in.
    def layout(self):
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
        try:
            return jail.hold(jail.JailSpec(chdir=Path("/"), mounts=tuple(mounts), forward=forward),
                             self.shared)
        except OSError as exc:
            raise BrowserError(f"a folder its browser was given was changed meanwhile ({exc})"
                               ) from exc

    # Returns: The command that starts the browser in its jail ``layout``.
    def argv(self, layout) -> list[str]:
        from harness.runtime import jail

        flags = CHROME_FLAGS if self.profile is None else tuple(
            f"--user-data-dir={self.profile}" if f.startswith("--user-data-dir=") else f
            for f in CHROME_FLAGS)
        inner = ["/bin/sh", "-c", 'exec "$0" "$@" 3<&0 4>&1 </dev/null >/dev/null',
                 str(self.browser), *flags]
        return jail.argv(layout, inner, missing=BrowserError(
            "bubblewrap (bwrap) is not installed, so the browser cannot be kept in a sandbox of "
            "its own"))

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
        for held in self.waiting():
            with contextlib.suppress(Exception):
                self.answer(held["id"], False, by="the run ended")
        if self._server is not None:
            with contextlib.suppress(Exception):
                self._server.shutdown()
        for c in list(self._clients.values()):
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

    # Sends one message (ended by its NUL) to the browser.
    def _write(self, data: bytes) -> None:
        with self._wlock:
            if self._to < 0:
                raise BrowserError("the browser is closed")
            view = memoryview(data)
            while view:
                n = os.write(self._to, view)
                view = view[n:]

    # Sends the relay's own command, its answer given to ``then`` (or ignored).
    def _send(self, method: str, params: dict | None = None, session: str = "",
              then: Callable[[dict], None] | None = None) -> None:
        n, data = self._relay.own(method, json.dumps(params or {}), session, then is not None)
        if then is not None:
            self._then[n] = then
        with contextlib.suppress(BrowserError, OSError):
            self._write(data)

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
        while True:
            try:
                data = os.read(self._from, 1 << 20)
            except OSError:
                break
            if not data:
                break
            self._relay.feed(data)
            while (acts := self._relay.next(self)) is not None:
                with contextlib.suppress(Exception):  # one bad message never ends the relay
                    self._do(acts)
        for c in list(self._clients.values()):
            with contextlib.suppress(Exception):
                c.ws.close()

    # Does what a message came to (browser_relay.rs's Act), in its order.
    def _do(self, acts: list[tuple]) -> None:
        for act in acts:
            match act:
                case ("send", client, text):
                    if (c := self._clients.get(client)) is not None:
                        c.send(text)
                case ("forward", n, data):
                    self._forward(n, data)
                case ("command", method, params, session):
                    self._send(method, params, session)
                case ("told", n, text):
                    if (then := self._then.pop(n, None)) is not None:
                        then(json.loads(text))
                case ("answered", rid):
                    self._go_on(rid)
                case ("record", row):
                    self.record.add(row)
                case ("event", doc):
                    self.on_event(doc)
                case ("picture", aid, session):
                    self._picture(aid, session)
                case ("limit", why, limit):
                    if not self.stopped_why:
                        self.stopped_why = why
                        self.on_event({"event": "browser_limit", "why": why, "limit": limit})
                case ("downloaded", guid, row):
                    self._downloaded(self.downloads / guid, row)
                case ("remove", guid):
                    with contextlib.suppress(OSError):
                        (self.downloads / guid).unlink()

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
                ("Browser.setDownloadBehavior", {
                    "behavior": "allowAndName", "eventsEnabled": True,
                    "downloadPath": str(self.downloads)})):
            got = self._call(method, params)
            if "result" not in got:
                raise BrowserError(f"the browser refused {method}: "
                                   f"{(got.get('error') or {}).get('message') or self.tail()}")

    # Lets a paused answer go on; as a request where the browser takes it for one.
    def _go_on(self, rid: str) -> None:
        def then(msg: dict) -> None:
            if "error" in msg:
                self._send("Fetch.continueRequest", {"requestId": rid})

        self._send("Fetch.continueResponse", {"requestId": rid}, then=then)

    # Returns: Why a page or frame may not load ``url``, or "" (asked by a paused document's load).
    def _page_refusal(self, url: str) -> str:
        return url_refusal(url, local=self.local)

    # A request the browser paused (Fetch, the browser target): a document's load is checked,
    # counted when it is a tab's page, and recorded; a request that would log in, pay or buy
    # is held for the person's approval; the rest go on.
    def _paused(self, p: dict) -> None:
        self._do(self._relay.paused(json.dumps(p), self))

    # Pictures what the page shows while approval ``aid`` waits (SCREEN_EVERY, for at most
    # SCREEN_FOR): a PNG written whole (a temporary file renamed over it, 0600, never through a
    # link) into the run's browser-screens folder. ``sid`` is the relay's session on the page
    # that asked, else its first page's.
    def _picture(self, aid: str, sid: str) -> None:
        if self.record.path is None:
            return
        folder = self.record.path.parent / SCREENS

        def loop() -> None:
            end = time.monotonic() + SCREEN_FOR
            while not self._closed.is_set() and time.monotonic() < end:
                if not self._relay.waits(aid):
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
        acts = self._relay.answer(str(aid), bool(approved), by)
        if acts is None:
            return False
        self._do(acts)
        return True

    # Returns: The approvals still waiting: [{"id", "action", "url"}].
    def waiting(self) -> list[dict]:
        return [{"id": k, "action": action, "url": url}
                for k, action, url in self._relay.waiting()]

    # Records the finished download ``path`` with its size and hash.
    def _downloaded(self, path: Path, row: dict) -> None:
        if path.is_file() and not path.is_symlink():
            with open(path, "rb") as f:
                sha256 = hashlib.file_digest(f, "sha256").hexdigest()
            row.update(path=str(path), bytes=path.stat().st_size, sha256=sha256)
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
            sock_compat.no_files(self._server.socket)
            os.chmod(self.socket, 0o600)
        threading.Thread(target=self._server.serve_forever, daemon=True,
                         name="browser-relay-endpoint").start()

    # Serves one entry connection: its own session on the browser target, then each of its
    # messages checked and sent on.
    def _client(self, ws) -> None:
        got = self._call("Target.attachToBrowserTarget")
        root = str((got.get("result") or {}).get("sessionId") or "")
        if not root:
            with contextlib.suppress(Exception):
                ws.close()
            return
        c, key = _Client(ws), self._relay.join(root)
        self._clients[key] = c
        try:
            for raw in ws:
                self._from_client(key, raw)
        except Exception:  # noqa: BLE001, S110 - the connection ended
            pass
        finally:
            c.closed = True
            self._relay.leave(key)
            self._clients.pop(key, None)
            self._send("Target.detachFromTarget", {"sessionId": root})

    # One message from entry connection ``key``: refused with why (answered at once, nothing
    # sent), or sent on in its own session, its parameters held to the run's places where they
    # name one; one that is no JSON object is ignored.
    def _from_client(self, key: int, raw: str | bytes) -> None:
        if isinstance(raw, bytes):
            try:
                raw = raw.decode(json.detect_encoding(raw))
            except ValueError:
                return
        self._do(self._relay.command(key, raw, self))

    # Sends an entry's command ``n`` to the browser; the entry is told when it is closed.
    def _forward(self, n: int, data: bytes) -> None:
        try:
            self._write(data)
        except (BrowserError, OSError):
            if (told := self._relay.unsent(n)) is not None:
                client, text = told
                self._do([("send", client, text)])

    # Returns: Whether ``path`` is a file a page may be given: absolute, and, links resolved,
    #   inside one of the run's upload folders (theirs resolved too).
    def _uploadable(self, path: str) -> bool:
        if not os.path.isabs(path):
            return False
        p = Path(os.path.realpath(path))
        return any(u == p or u in p.parents for u in (Path(os.path.realpath(r))
                                                      for r in self.uploads))

    # Returns: Why an entry's command may not navigate a tab to ``url``, or "".
    def _navigation_refusal(self, url: str) -> str:
        return navigation_refusal(url, local=self.local)

    # Returns: Why the command ``method`` of entry connection ``key`` (None: of none) may not be
    #   sent in session ``sid``, or "".
    def _refusal(self, key: int | None, sid: str, method: str, params: dict) -> str:
        return self._relay.refusal(key or 0, sid, method, json.dumps(params), self)
