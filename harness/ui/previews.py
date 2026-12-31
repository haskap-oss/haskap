# harness/ui/previews.py
# Purpose: An entry's live preview in the person's browser (manifest sandbox.preview): the
#   servers it starts on loopback inside its jail (a dev server, Impeccable's live-edit server
#   with its picker), listed from its bridge's ports.json (adapters/_shared/injail/
#   preview_bridge.py), and the one the person opens served on the same port of this computer,
#   so the page's own addresses (http://localhost:<port>/..., its hot reload, its live script's
#   calls back to its server) work as they would on the person's own machine. A signed-in
#   request makes a short-lived address for it; only a browser that opened that address (a
#   cookie for that port, set from it) is served; anything else is refused. Each preview ends
#   when its run's jail is gone or the person closes it. Browsers send a cookie to every port of a
#   computer, so what a page of another run asks of a preview, and what any other page asks of the
#   person's own terminal (harness.entries.terminal_words), is refused by the page it says it is
#   from (Origin; for a picture, a script or a frame, Referer), or by its saying only that it is from
#   another port (Sec-Fetch-Site), and no jail is given a preview's cookie. A run on a machine is served alike:
#   its preview folder here holds a stand-in for the bridge there (harness.entries.inbound
#   serve_machine_bridge), its socket's connections joined to the ones the bridge there keeps
#   open home through a tunnel, and its list of ports said from there.
# Used by: harness.ui.entries_routes (POST /api/run/<id>/preview), harness.ui.host_runs (the run
#   view's previews, and the ports it exposes to this computer: exposed_of),
#   tests/ui/test_previews.py.

from __future__ import annotations

import contextlib
import json
import secrets
import threading
from pathlib import Path

from harness import paths
from harness.entries import terminal_words
from harness.platform import native
from harness.runtime import file_lock, private_json
from harness.ui.words import tr

_PART = native.part("previews")

DIR = "haskap-preview"
QUERY = "__haskap_preview"
# How long a bridge's list of ports may be old before its run is taken to be gone.
FRESH_S = 10.0
# The longest head of a request, in bytes: a longer one is refused.
MAX_HEAD = _PART.MAX_HEAD
# Whose page each port showed last, kept in Haskap's state folder (which no jail can write) for its next start, as
# pages stay open in the browser: how many of them, the newest.
SHOWED, MOST_SHOWED = "previews-showed.json", 300
_PREVIEWS: dict[int, Preview] = {}
_LOCK = threading.Lock()


# Returns: A request's head ``head`` without the cookies that open previews: a page's server has no use for
#   them, and another run's is among them.
def _without_ours(head: bytes) -> bytes:
    return _PART.without_ours(head)


# Returns: The ports its bridge lists now in ``d`` (none when its list is old or missing). The jail can write there:
#   a pipe in the list's place, or a link to what has no end, would hold the run's page.
def ports_in(d: Path, now: float | None = None) -> list[int]:
    return _PART.ports(d, now, FRESH_S)


# Returns: The run's live previews now, as its page shows them: [{"step", "port", "open"
#   (Haskap serves it now), "url" (its address once open, without its one-time part)}].
def of_run(folder: Path) -> list[dict]:
    out = []
    for step, d, ports in _PART.of_run(folder, DIR, FRESH_S):
        for port in ports:
            with _LOCK:
                live = _PREVIEWS.get(port)
            out.append({"step": step, "port": port,
                        "open": live is not None and live.where == d and live.alive(),
                        "url": f"http://localhost:{port}/"})
    return out


# Returns: The ports the run in ``folder`` exposes to this computer now (an entry point's
#   LaunchPlan.exposed_port: ZAP's proxy for the person's own browser, harness.entries.inbound
#   serve_exposed), while it is served (its file said again within FRESH_S): [{"step", "what"
#   (what listens), "address" (host:port on this computer), "port" (that port), "inside" (its
#   port in the jail)}].
def exposed_of(folder: Path, now: float | None = None) -> list[dict]:
    from harness.entries.inbound import exposed_file

    return _PART.exposed(folder, DIR, exposed_file(Path("scratch") / DIR).name, now, FRESH_S)


# One preview served on this computer's ``port``: its connections joined, through the bridge in
# ``where``, to the same port in the jail, for a browser holding its cookie. (Rust serves them, and reads
# each request: native src/ui/previews.rs.)
class Preview:
    def __init__(self, where: Path, port: int):
        self.where, self.port = Path(where), port
        self.token = secrets.token_urlsafe(24)
        self.cookie = f"haskap_preview_{port}"
        self._served = _PART.Served(self.where, port, QUERY, self.cookie, self.token,
                                    terminal_words.kept_file(self.where.parent), terminal_words)

    def alive(self) -> bool:
        return self._served.alive()

    def close(self) -> None:
        self._served.close()


# Returns: A connection to the bridge in folder ``where`` (harness.entries.terminal_words).
connect = terminal_words.reach


# Returns: Whose page each port showed last, as SHOWED keeps it, oldest first: [(port, preview folder)]; [] when it is
#   not there or damaged.
def _showed() -> list[tuple[int, str]]:
    try:
        rows = json.loads(file_lock.read_text(paths.state_dir() / SHOWED))
        return [(port, where) for port, where in rows
                if type(port) is int and 0 < port < 65536 and isinstance(where, str)]
    except (OSError, ValueError, TypeError, RecursionError):
        return []


# Opens the preview of port ``port`` of the run in ``folder`` (its step ``step``), or gives its
#   address again when it is open.
# Returns: (status, {"url": the short-lived address}) or (status, {"error"}).
def open_preview(folder: Path, step: str, port: int) -> tuple[int, dict]:
    steps = {name: (d, ports) for name, d, ports in _PART.of_run(folder, DIR, FRESH_S)}
    found, ports = steps.get(step, (None, ()))
    if found is None or port not in ports:
        return 404, {"error": tr("Nothing is listening on port {port} in that step now.",
                                 port=port)}
    with _LOCK:
        live = _PREVIEWS.get(port)
        if live is not None and not (live.where == found and live.alive()):
            live.close()
            live = None
        if live is None:
            before = _showed()
            _PART.showed_before(before)
            try:
                live = Preview(found, port)
            except OSError:
                return 409, {"error": tr("Port {port} is in use on this computer, so its "
                                         "preview cannot open there: stop what uses it and try "
                                         "again.", port=port)}
            _PREVIEWS[port] = live
            now = [*(row for row in before if row[0] != port), (port, str(found))][-MOST_SHOWED:]
            if now != before:
                # (Not kept, it is still known until Haskap ends.)
                with contextlib.suppress(OSError):
                    private_json.write_json(paths.state_dir() / SHOWED, now)
    return 200, {"url": f"http://localhost:{port}/?{QUERY}={live.token}", "port": port}


# Closes the preview on ``port`` (nothing when none is open). Returns: whether one was.
def close_preview(port: int) -> bool:
    with _LOCK:
        live = _PREVIEWS.pop(port, None)
    if live is None:
        return False
    live.close()
    return True
