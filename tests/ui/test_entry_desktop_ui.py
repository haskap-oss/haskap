# tests/ui/test_entry_desktop_ui.py
# Purpose: Checks in a real Chrome what jcode offers on the person's own desktop, in its Setup (page/entry_desktop.js,
#   harness/entries/desktop_helpers.py): each row off until Turn on; the talk key waits, with the arcs, for the desktop
#   that asks for the keys and then says them; a key read from the keyboard says what that right means; the icon; the
#   lines for Waybar with their copy buttons; off again. By keyboard, at desktop and phone width, light and dark.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for screenshots (its
#   "entry-desktop" folder).
#
# The desktop is a stand-in on a D-Bus of the test's own, and no keyboard is read.

from __future__ import annotations

import pytest

from adapters.jcode_adapter import keys, voice
from harness.entries import desktop_helpers, install_queue, setup
from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.desktop_bus import Desktop
from tests.support.shots import shots_folder
from tests.ui.test_entry_run_ui import _page
from tests.ui.test_model_picker import _media
from tests.ui.test_workflow_manage_ui import WIDE

pytest.importorskip("jeepney", reason="jeepney (requirements.lock) is not installed here")
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
SHOTS = shots_folder("entry-desktop")
ROWS = """return [...document.querySelectorAll('[data-part=entry-desktop-row]')].map(r => ({id: r.dataset.row, on: r.dataset.on === '1',
    turn: r.querySelector('[data-part=entry-desktop-turn]').innerText, text: r.innerText,
    state: (r.querySelector('[data-part=entry-desktop-state]') || {}).innerText || '',
    waits: !!r.querySelector('[data-part=entry-desktop-state] .ui-in'),
    choice: (r.querySelector('select') || {}).value || ''}))"""


@pytest.fixture
def shown(journey, tmp_path, monkeypatch):
    real = install_queue.state_of
    monkeypatch.setattr(install_queue, "state_of", lambda e: {**real(e), "installed": True} if e.id == "jcode" else real(e))
    monkeypatch.setattr(setup, "_installed", lambda e: e.id == "jcode")
    monkeypatch.setattr(voice, "offered", lambda: {voice.NARI})
    monkeypatch.setattr(keys, "keyboards", lambda: [{"id": f"/dev/input/by-id/usb-{x}-event-kbd", "name": n} for x, n in (
        ("a", "AT Translated Set 2 keyboard"), ("b", "Logitech K380"))])
    monkeypatch.setattr(keys, "may_read", lambda names: False)
    (tmp_path / "run").mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    d = Desktop(tmp_path / "bus")
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", d.address)
    page = _page(journey, tmp_path)
    yield page, d
    page.close()
    desktop_helpers.stop()
    d.close()


def _row(page, n: int, holds: str) -> dict:
    page.js(f"await until(() => {{ const r = (() => {{ {ROWS} }})()[{n}]; return r && ({holds}); }}, 20000); return 1")
    return page.js(ROWS)[n]


# The rows in light and dark, and on a phone.
def _looks(page, name: str, part: str = "entry-desktop") -> None:
    for width, height in ((1280, 900), (390, 844)):
        page.size(width, height)
        page.js(f"document.querySelector('{part}').scrollIntoView({{block: 'start'}}); return 1")
        for scheme in ("light", "dark"):
            _media(page, scheme)
            page.js("await new Promise(r => setTimeout(r, 400)); return 1")
            assert page.js(WIDE) <= 1, (name, width)
            if SHOTS.name:
                page.shot(SHOTS / f"{name}-{width}-{scheme}.png")
    _media(page, "light")
    page.size(1280, 900)


def test_each_is_switched_on_and_off_in_its_setup(shown):
    page, d = shown
    d.asks.clear()
    page.js("location.hash = '#catalog/jcode'; await until(() => document.querySelector('[data-part=entry-desktop]'), 20000); return 1")
    got = page.js(ROWS)
    assert [(r["id"], r["on"], r["turn"]) for r in got] == [(x, False, "Turn on") for x in ("key", "icon", "bar")], got
    assert page.js("return document.querySelector('[data-part=entry-desktop] h6').textContent") == "On your desktop"
    _looks(page, "off", "[data-part=entry-desktop]")
    # The key, by keyboard: the desktop asks the person, and the row waits for it with the arcs.
    page.js("document.querySelector('[data-row=key] [data-part=entry-desktop-turn]').focus(); return 1")
    page.press("Enter")
    got = _row(page, 0, "r.on && r.waits && !/Starting/.test(r.state)")
    assert got["state"].startswith("Your desktop asks you which keys") and got["choice"] == "desktop", got
    assert page.js("return document.activeElement.getAttribute('aria-label')") == "Turn off: Talk key"
    _looks(page, "key-waits", "[data-row=key]")
    d.asks.set()
    got = _row(page, 0, "r.state.startsWith('On')")
    assert got["state"] == "On: hold Ctrl+Alt+Space" and "Change the keys" in got["text"], got
    assert [r["id"] for r in page.js(ROWS)] == ["key", "open", "icon", "bar"]
    _looks(page, "key-on", "[data-row=key]")
    page.click("[data-row=key] [data-part=entry-desktop-button]")
    page.js("await new Promise(r => setTimeout(r, 300)); return 1")
    assert d.configured
    # One the desktop does not have: what reading the keyboard means, and that Haskap does not ask for it.
    page.js("const s = document.querySelector('[data-row=key] select'); s.value = 'copilot'; s.onchange(); return 1")
    got = _row(page, 0, "r.choice === 'copilot' && /passwords too/.test(r.text)")
    assert "passwords too" in got["text"] and got["state"] == "Choose the keyboard it is read from.", got
    page.js("document.querySelector('[data-row=key] [data-part=entry-desktop-many] input').click(); return 1")
    got = _row(page, 0, "/right/.test(r.state)")
    assert got["state"] == "Your account does not have the right to read this keyboard.", got
    assert list(d.sessions.values()) == [False], "the desktop's own shortcut is let go"
    _looks(page, "key-copilot", "[data-row=key]")
    # The meter: what the person adds themselves, each with its copy button.
    page.click("[data-row=bar] [data-part=entry-desktop-turn]")
    got = _row(page, 3, "r.on")
    assert "Haskap changes nothing in Waybar" in got["text"] and "custom/jarvis-voice" in got["text"], got
    assert page.js("return document.querySelectorAll('[data-row=bar] [data-part=entry-desktop-code] button').length") == 3
    _looks(page, "bar", "[data-row=bar]")
    page.click("[data-row=icon] [data-part=entry-desktop-turn]")
    assert _row(page, 2, "r.on")["state"] == ""
    # A refusal is said at its row, and the rest stays.
    for n in ("key", "icon", "bar"):
        page.click(f"[data-row={n}] [data-part=entry-desktop-turn]")
        page.js(f"await until(() => document.querySelector('[data-row={n}]').dataset.on === '0', 10000); return 1")
    assert not desktop_helpers._RUNS and [r["on"] for r in page.js(ROWS)] == [False] * 3
    assert not page.errors, page.errors


def test_what_goes_wrong_is_said_at_its_row(shown, monkeypatch):
    page, _d = shown
    page.js("location.hash = '#catalog/jcode'; await until(() => document.querySelector('[data-part=entry-desktop]'), 20000); return 1")

    def no(state, entry, body):
        raise ValueError("there is no room left on this disk")

    monkeypatch.setattr(desktop_helpers, "take", no)
    page.click("[data-row=icon] [data-part=entry-desktop-turn]")
    page.js("await until(() => document.querySelector('[data-row=icon] [data-part=entry-desktop-said]').innerText, 10000); return 1")
    assert page.js("return document.querySelector('[data-row=icon] [data-part=entry-desktop-said]').innerText") \
        == "There is no room left on this disk."
    assert not page.js("return document.querySelector('[data-row=icon] [data-part=entry-desktop-turn]').disabled")
