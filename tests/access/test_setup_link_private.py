# tests/access/test_setup_link_private.py
# Purpose: Checks that a setup link's token is never on a command line or in a log: the
#   browser setup starts gets a private page that opens the link, and `harness ui` prints
#   the link only to a terminal (docs/install/access.md, The setup link).
# Used by: pytest (scripts/run_tests.py collects it).
#
# Any user of a shared computer can read another user's process command lines, and the
# background UI's output is kept in ui-<port>.log. Either would let that user enroll as
# the owner first. Runs on the real UI server (tests/support/owner_auth_world.py) and, for
# the page, in headless Chrome.

from __future__ import annotations

import os
import stat
import sys
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from harness import cli, setup_cli
from harness.access import setup as access_setup
from tests.support import owner_auth_world, testroot

ROOT = Path(__file__).resolve().parents[2]
auth = owner_auth_world.auth


# Returns: what webbrowser.open was given by setup_cli.open_browser(link) (a display set),
#   one address per call.
def _opened(monkeypatch, link: str) -> list[str]:
    import webbrowser

    given: list[str] = []
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: given.append(url) or True)
    assert setup_cli.open_browser(link) is True
    return given


# The browser is started with the address of a 0600 page, never with the token; in Chrome
# that page opens the setup page with the link's grant, and once the setup page has read
# its status the page is removed. A newer link removes an unopened page too.
@pytest.mark.browser
def test_the_browser_setup_opens_never_sees_the_token_on_its_command_line(
        auth, monkeypatch, tmp_path):
    from tests.support.browser import CHROME, Page

    if CHROME is None:
        pytest.skip("no headless Chrome here")
    w = auth
    token = w.grant()
    [given] = _opened(monkeypatch, f"{w.base}/#setup={token}")
    assert token not in given and given.startswith("file://"), given
    page_file = access_setup.page_path()
    assert given == page_file.resolve().as_uri()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(page_file.stat().st_mode) == 0o600
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(page_file.parent.stat().st_mode) == 0o700
    page = Page(tmp_path / "chrome")
    try:
        page.goto(given)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not page.js(
                "try { return location.protocol === 'http:' && "
                "!!document.getElementById('wz-email'); } catch (e) { return false; }"):
            time.sleep(0.1)
        assert page.js("return location.origin") == w.base
        assert page.js("return !!document.getElementById('wz-email')"), "the setup page opened"
        assert page.js("return location.hash") == "", "the page keeps the token out of its address"
    finally:
        page.quit()
    assert not page_file.exists(), "removed once the setup page read its status"
    # A page nobody opened goes with the link it held.
    _opened(monkeypatch, f"{w.base}/#setup={w.grant()}")
    assert page_file.exists()
    w.grant()
    assert not page_file.exists()


# Without a display or with the browser off nothing is opened and no page is written; an
# address without a token is opened as it is.
def test_no_page_is_written_when_no_browser_is_opened(auth, monkeypatch):
    w = auth
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    assert setup_cli.open_browser(f"{w.base}/#setup={w.grant()}") is False
    assert not access_setup.page_path().exists()
    assert _opened(monkeypatch, w.base + "/") == [w.base + "/"]
    assert not access_setup.page_path().exists()


# Runs `harness ui` on a free port with serve_forever stopped at once and stdout a
# terminal when `terminal` is set.
# Returns: what it printed.
def _ui(monkeypatch, capsys, tmp_path, *, terminal: bool, extra: tuple = ()) -> str:
    # Replaces serve_forever so `harness ui` returns at once.
    def stop(self, *a, **k):
        raise KeyboardInterrupt

    monkeypatch.setattr(ThreadingHTTPServer, "serve_forever", stop)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: terminal)
    port = testroot.free_port("127.0.0.1")
    assert cli.main(["--config", str(ROOT / "config/pipeline.yaml"), "--tickets-root",
                     str(tmp_path / "tickets"), "ui", "--port", str(port), *extra]) == 0
    return capsys.readouterr().out


# `harness ui` with its output going to a file (as ./setup.sh starts it, into
# ui-<port>.log) prints no link and makes no grant, so a link a terminal holds keeps
# working; with --open it opens the setup page without printing the token.
def test_harness_ui_writes_no_setup_link_where_its_output_is_not_a_terminal(
        monkeypatch, capsys, tmp_path):
    import webbrowser

    held = access_setup.begin().token
    out = _ui(monkeypatch, capsys, tmp_path, terminal=False)
    assert "#setup=" not in out and "./setup.sh link" in out, out
    assert access_setup.check(held) == access_setup.FIRST_RUN, "the terminal's link still works"
    given: list[str] = []
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: given.append(url) or True)
    out = _ui(monkeypatch, capsys, tmp_path, terminal=False, extra=("--open",))
    assert "#setup=" not in out and "opened in a browser" in out, out
    assert [u.startswith("file://") for u in given] == [True]
    assert "#setup=" in access_setup.page_path().read_text(encoding="utf-8")
