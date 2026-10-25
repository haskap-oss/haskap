# tests/ui/test_viewer_clock.py
# Purpose: Checks that clock times in the sentences Haskap writes for the page are the viewer's local times, not the server's.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The page sends its time zone with every API call (harness.ui.clock.HEADER); the UI server
# reads it per request (Handler.parse_request), and every sentence part that names a clock time
# (harness.providers.accounts.clock_text, the server's "at 14:05", the setup notice, the
# execution evidence) says it in that zone. A request without it, or with a name that is no
# zone, uses the computer's own zone. The server here runs in UTC, as a real one did.

from __future__ import annotations

import io
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[2]
VANCOUVER = "America/Vancouver"


# The server process in UTC (TZ=UTC), as the live one that said "19:32" for a 12:32 viewer.
@pytest.fixture
def utc_server(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


# Returns: The UI's request handler after it read a request with these header lines.
def _read(lines: bytes):
    from harness.ui import server

    h = server.Handler.__new__(server.Handler)
    h.rfile, h.wfile = io.BytesIO(lines + b"\r\n"), io.BytesIO()
    h.raw_requestline = b"GET /api/providers HTTP/1.1\r\n"
    h.client_address, h.request_version, h.close_connection = ("127.0.0.1", 0), "HTTP/1.1", True
    h.command = None
    assert h.parse_request()
    return h


# A usage reading taken at 19:32 UTC is "12:32" for a viewer in Vancouver (PDT), in the limit
# sentences and the server's own "at" words, when the page sent its zone; the next request
# without one says the server's own time, and a name that is no zone is ignored.
def test_clock_times_in_sentences_are_the_viewers_local_times(utc_server):
    from harness.providers import accounts
    from harness.ui import clock, execution, server

    at = datetime(2026, 10, 21, 19, 32, tzinfo=ZoneInfo("UTC")).timestamp()
    local = datetime.fromtimestamp(at, ZoneInfo(VANCOUVER))
    today = datetime.now(ZoneInfo(VANCOUVER)).date() == local.date()
    _read(f"{clock.HEADER}: {VANCOUVER}\r\n".encode())
    assert accounts.clock_text(at) == (local.strftime("%H:%M") if today
                                       else local.strftime("%d %b %H:%M"))
    assert local.strftime("%H:%M") == "12:32" and "12:32" in server._at(at)
    assert execution._clock("2026-10-21T19:32:00+00:00") == "12:32"
    _read(b"")
    assert "19:32" in accounts.clock_text(at) and "19:32" in server._at(at)
    _read(f"{clock.HEADER}: ../../etc/passwd\r\n".encode())
    assert "19:32" in accounts.clock_text(at)


# The page sends its own time zone with every API call it makes. api() and apiRaw() are the two
# helpers that carry the browser's session to the server (apiRaw() for a binary or text download);
# every call the page makes after sign-in goes through one of them, and both add the zone header.
# The one documented exception is the pre-sign-in bootstrap GET /api/auth/status (authStatus), made
# before a session or zone is established and carrying the session only; no other raw fetch carries
# a session, so nothing after sign-in bypasses api()/apiRaw() and the header.
def test_the_page_sends_its_time_zone_with_every_api_call():
    import re

    from harness.ui import clock

    page = (ROOT / "harness" / "ui" / "index.html").read_text()
    api = page[page.index("const api = async (p, o) => {"):page.index("const apiRaw = async (p, o) => {")]
    api_raw = page[page.index("const apiRaw = async (p, o) => {"):page.index("const reachError")]
    assert f"'{clock.HEADER}': VIEWER_ZONE" in api, api
    assert f"'{clock.HEADER}': VIEWER_ZONE" in api_raw, api_raw
    assert "const VIEWER_ZONE = (() => { try { return Intl.DateTimeFormat().resolvedOptions()" \
           ".timeZone" in page
    # The only fetch that carries the session inline (not through api()/apiRaw(), which assemble it
    # into their options with the zone) is the /api/auth/status bootstrap.
    inline = [page[m.start():m.end()] for m in re.finditer(r"fetch\([^)]*X-Haskap-Session", page)]
    assert inline == ["fetch('/api/auth/status', {headers: {'X-Haskap-Session"], inline
