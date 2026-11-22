# tests/providers/test_runtime_readiness_ui.py
# Purpose: Checks what Settings, Models says about the runtimes ./setup.sh installs, installed
#   or missing.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The subscriptions that run on a runtime (Claude, GLM Coding Plan, ChatGPT, Kimi Code) are not
# connected here, so each is a line in Connect another whose Connect opens its pop-up with the
# sign-in (Connected / Connect another, cf143f62). Installed, a runtime is not mentioned at all:
# neither the line nor the pop-up shows a setup command or a path, only the installed CLI's own
# version, and the sign-in is offered. When one is missing on this computer, only its own pop-up
# says so, in one setup message with the command that installs it, and its sign-in is disabled;
# the others are unchanged. Installing a runtime does not connect an account.
# The runtimes are the real pinned ones ./setup.sh installed, found through a
# toolchains folder made for this test that links to them, so "missing" is a
# real absence, not a patched answer. Desktop width; HASKAP_TEST_SHOTS names a
# directory for screenshots.

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from harness.runtime import toolchains
from tests.providers.test_provider_cards_ui import open_page, shot
from tests.providers.test_provider_keys import _call
from tests.support.browser import CHROME

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

RUNTIME_ROUTES = ("claude-code", "glm-coding", "chatgpt", "kimi-code")
NAMES = {"node": toolchains.node_home, "codex": toolchains.codex_home_dir,
         "kimi_code": toolchains.kimi_code_home_dir, "claude_code": toolchains.claude_code_home_dir}
FOUND = {"node": toolchains.node, "codex": toolchains.codex, "kimi_code": toolchains.kimi_code,
         "claude_code": toolchains.claude_code}


# Returns the home directory of each pinned runtime found installed here.
def _installed_here() -> dict[str, Path]:
    return {k: NAMES[k]() for k, found in FOUND.items() if found() is not None}


REAL = _installed_here()
needs_runtimes = pytest.mark.skipif(
    len(REAL) < 4 and os.environ.get("HASKAP_CODEX_TESTS") != "required",
    reason="the pinned runtimes are not installed here (./setup.sh)")


# Makes a toolchains folder of links to the installed runtimes, leaving out
# those named in `without`, and points HASKAP_TOOLCHAINS at it.
def _toolchains(tmp_path: Path, monkeypatch, without: tuple[str, ...] = ()) -> None:
    root = tmp_path / "toolchains"
    root.mkdir()
    for key, home in REAL.items():
        if key not in without:
            (root / home.name).symlink_to(home, target_is_directory=True)
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(root))


# Per runtime route: its Connect another line's text, then its Connect pop-up as drawn (whether
# its setup message is drawn, its text, its installed-version line, its sign-in button's label and
# state), each pop-up closed again before the next one opens.
POPUPS = """const out = {};
for (const id of %s) {
  const row = await until(() => document.getElementById('connect-row-' + id), 30000);
  document.getElementById('connect-' + id).click();
  const c = await until(() => document.querySelector('.modal [data-part=connect-pop]')
    && document.querySelector('.modal #route-' + CSS.escape(id)), 15000);
  const btn = c.querySelector('button.primary');
  const v = document.getElementById('runtime-version-' + id);
  out[id] = {row: row.innerText, setup: !!document.getElementById('runtime-' + id),
             text: c.innerText, version: v ? v.innerText.trim() : '',
             signin: btn ? {label: btn.innerText.trim(), disabled: btn.disabled} : null};
  c.closest('.modal').closeSettingsPop();
  await until(() => !document.querySelector('.modal [data-part=connect-pop]'), 15000);
}
return out;"""


# Waits for Connect another and returns, per runtime route, its line's text and what its Connect
# pop-up shows (POPUPS).
def _popups(page) -> dict:
    return page.js(POPUPS % json.dumps(list(RUNTIME_ROUTES)))


# Opens route rid's Connect pop-up and leaves it open, for its screenshot.
def _open_popup(page, rid: str) -> None:
    page.click(f"#connect-{rid}")
    page.js(f"await until(() => document.querySelector('.modal #route-{rid}'), 15000); return 1")


# Returns the runtime-backed routes from GET /api/providers, by route id.
def _listing(journey) -> dict:
    status, data = _call(journey, "GET", "/api/providers")
    assert status == 200, data
    return {r["id"]: r for c in data["cards"] for r in c["routes"] if r["id"] in RUNTIME_ROUTES}


# With every runtime installed: the listing says installed and not connected, no line or pop-up
# shows a setup message, setup command or path, each pop-up names its installed CLI's version,
# and the ChatGPT and Kimi Code sign-ins are enabled.
@needs_runtimes
def test_installed_runtimes_leave_no_setup_text_anywhere(journey, tmp_path, monkeypatch):
    _toolchains(tmp_path, monkeypatch)
    listing = _listing(journey)
    assert all(listing[r]["runtime"]["installed"] for r in RUNTIME_ROUTES), listing
    # Installed is not connected: each still waits for its own sign-in or key.
    assert not any(listing[r]["connected"] for r in RUNTIME_ROUTES)
    page = open_page(journey, tmp_path, "desktop")
    try:
        seen = _popups(page)
        _open_popup(page, "chatgpt")
        shot(page, "runtimes-installed-chatgpt-desktop.png", "route-chatgpt")
        assert not page.errors, page.errors
    finally:
        page.close()
    codex = toolchains.declared()["codex"]["version"]
    for rid in RUNTIME_ROUTES:
        got = seen[rid]
        assert got["setup"] is False, rid
        # No installation instructions or paths on a line or in a pop-up; the installed CLI's own
        # version is one quiet line ("Codex CLI 0.x.y"), apart from any model identifier.
        for technical in ("setup.sh", "./setup", "/home/", "toolchains"):
            assert technical not in got["row"] and technical not in got["text"], (rid, technical)
        assert got["version"] and got["version"] in got["text"], (rid, got)
    assert seen["chatgpt"]["version"] == f"Codex CLI {codex}"
    assert seen["chatgpt"]["signin"] == {"label": "Continue with ChatGPT", "disabled": False}
    assert seen["kimi-code"]["signin"]["disabled"] is False


# With Codex missing: only ChatGPT's Connect pop-up shows "./setup.sh install codex" and a
# disabled sign-in; the other runtime-backed lines and pop-ups are unchanged.
@needs_runtimes
def test_a_missing_codex_is_a_setup_message_on_its_own_entry_only(journey, tmp_path, monkeypatch):
    _toolchains(tmp_path, monkeypatch, without=("codex",))
    listing = _listing(journey)
    assert listing["chatgpt"]["runtime"] == {"installed": False, "install_hint": "./setup.sh install codex"}
    assert all(listing[r]["runtime"]["installed"] for r in RUNTIME_ROUTES if r != "chatgpt")
    page = open_page(journey, tmp_path, "desktop")
    try:
        seen = _popups(page)
        _open_popup(page, "chatgpt")
        shot(page, "runtimes-codex-missing-chatgpt-desktop.png", "route-chatgpt")
        assert not page.errors, page.errors
    finally:
        page.close()
    chatgpt = seen["chatgpt"]
    assert chatgpt["setup"] is True and "./setup.sh install codex" in chatgpt["text"]
    assert chatgpt["signin"]["disabled"] is True
    # The other runtime-backed entries are untouched by it.
    for rid in ("claude-code", "glm-coding", "kimi-code"):
        got = seen[rid]
        assert got["setup"] is False and "setup.sh" not in got["text"] and "setup.sh" not in got["row"], rid
    assert seen["kimi-code"]["signin"]["disabled"] is False
