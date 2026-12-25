# tests/ui/test_login_start_ui.py
# Purpose: Checks in a real Chrome Start Haskap when I log in (Settings, Notifications;
#   page/notifications.js notifLoginRow): in a browser it is Haskap's own (harness.runtime.login_start) or,
#   where it cannot be set, says it is the desktop app's; in the desktop app (its actions stood in for) it
#   is beside the tray, follows what the app says the computer has, and goes back when nothing changed. And
#   what a schedule says of Haskap having to run, for each. Desktop and phone width, light, dark, Arabic.
# Used by: pytest (scripts/run_tests.py collects it). HASKAP_TEST_SHOTS names a directory for
#   screenshots (its "login-start" folder).

from __future__ import annotations

import pytest

from harness.runtime import language, login_start
from tests.journeys.test_ui_journey import CHROME
from tests.support import signin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_catalog_and_results import ui  # noqa: F401 - the fixture
from tests.ui.test_workflow_manage_ui import WIDE

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("login-start")
AGENT = "Mozilla/5.0 ({}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Electron/45.0.0 Safari/537.36"
# The desktop app as the page has it: each action is kept, and the start at login answers as the app does.
APP = """window.asked = []; window.real = {can: true, on: false};
    window.nativeOpen = u => { asked.push(u); const m = /login\\?on=(.)$/.exec(u);
      if (m) { if (!window.stuck) real.on = m[1] === '1'; setTimeout(() => HaskapLogin.set(real), 20); } };
    HaskapLogin.set(real);"""
ROW = """const b = await until(() => document.getElementById('notif-login'), 10000), r = b.closest('.set-row');
    return {on: b.getAttribute('aria-checked'), text: r.innerText.replace(/\\s+/g, ' '), said: document.getElementById('notif-status').innerText,
        before: r.previousElementSibling ? r.previousElementSibling.innerText.split('\\n')[0] : ''}"""


# Opens the settings, in the desktop app on ``system`` when one is named.
def _open(server, tmp_path, size=(1280, 900), system=""):
    page = Page(tmp_path / "chrome", *size)
    page.call("Emulation.setFocusEmulationEnabled", enabled=True)
    if system:
        page.call("Emulation.setUserAgentOverride", userAgent=AGENT.format(system))
    signin.open_signed_in(page, server, "/")
    page.js("await until(() => typeof NOTIF === 'object' && NOTIF.loaded, 20000); " + (APP if system else "")
            + "goSection('notifications'); await until(() => document.getElementById('notif-system')); return 1")
    return page


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("""const b = document.querySelector('#notif-app-card, #notif-start-card'); b.scrollIntoView({block: 'center'});
            await document.fonts.ready; await new Promise(r => setTimeout(r, 350)); return 1""")
        page.shot(SHOTS / name)


# Presses the switch and waits until it is ``want``.
def _press(page, want: str) -> dict:
    page.click("#notif-login")
    page.js("await until(() => { const b = document.getElementById('notif-login'); return !b.disabled && b.getAttribute('aria-checked') === '"
            + want + "'; }, 10000); return 1")
    return page.js(ROW)


RUNNING = "return wfsRunningWords()"


@pytest.mark.parametrize("size", [(1280, 900), (390, 844)])
def test_in_a_browser_it_is_haskaps_own(ui, tmp_path, size):  # noqa: F811
    page = _open(ui, tmp_path, size)
    try:
        got = page.js(ROW)
        assert got["on"] == "false" and "After a restart" in got["text"], got
        assert page.js(RUNNING) == (
            "Haskap has to be running at these times. It keeps running after you close this page, until you stop it. "
            "After the computer restarts, start Haskap again, or turn on **Start Haskap when I log in** in Settings, Notifications.")
        got = _press(page, "true")
        assert login_start.state()["on"] and "Haskap starts by itself" in got["text"] and got["said"] == "Haskap starts when you log in.", got
        assert page.js(RUNNING).endswith("After the computer restarts, it starts by itself when you log in.")
        for theme in ("light", "dark"):
            page.js(f"document.documentElement.setAttribute('data-theme', '{theme}'); return 1")
            assert page.js(WIDE) <= 1
            _shot(page, f"browser-{size[0]}-{theme}.png")
        _press(page, "false")
        assert not login_start.state()["on"] and not page.errors, page.errors
    finally:
        page.close()


# Where it cannot be set here, it says whose it is, with no switch.
def test_elsewhere_it_is_the_desktop_apps(ui, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(login_start, "_can", lambda: False)
    page = _open(ui, tmp_path)
    try:
        got = page.js("return {text: document.getElementById('notif-start-card').innerText, sw: !!document.getElementById('notif-login')}")
        assert "This setting is for the Haskap desktop app" in got["text"] and not got["sw"], got
        assert page.js(RUNNING).endswith("After the computer restarts, start Haskap again.")
        _shot(page, "for-the-app-light.png")
        assert not page.errors, page.errors
    finally:
        page.close()


def test_in_the_desktop_app_it_is_beside_the_tray(ui, tmp_path):  # noqa: F811
    page = _open(ui, tmp_path, system="X11; Linux x86_64")
    try:
        got = page.js(ROW)
        assert got["on"] == "false" and got["before"] == "Keep running in the tray when the window is closed", got
        assert page.js(RUNNING).startswith("Haskap has to be running at these times. It keeps running after you close its window, until you stop it. ")
        _shot(page, "app-off-light.png")
        got = _press(page, "true")
        assert page.js("return asked.filter(u => /login/.test(u))") == ["haskap://app/login?on=1"]
        assert not login_start.state()["on"], "the app's own, not the server's"
        _shot(page, "app-on-light.png")
        # Changed outside Haskap: the switch follows what the app says.
        page.js("real.on = false; HaskapLogin.set(real); return 1")
        assert page.js(ROW)["on"] == "false" and "After a restart" in page.js(ROW)["text"]
        # Not changed (the app said why): the switch goes back.
        page.js("window.stuck = true; return 1")
        page.click("#notif-login")
        page.js("await until(() => /Not saved/.test(document.getElementById('notif-status').innerText), 10000); return 1")
        assert page.js(ROW)["on"] == "false" and not page.errors, page.errors
    finally:
        page.close()


@pytest.mark.parametrize("tray", [False, True])
def test_on_windows_the_words_are_its_own(ui, tmp_path, tray):  # noqa: F811
    page = _open(ui, tmp_path, system="Windows NT 10.0; Win64; x64")
    try:
        page.js(f"NOTIF.settings.tray = {str(tray).lower()}; return 1")
        said = page.js(RUNNING)
        assert ("until you quit it" if tray else "Closing its window quits it, unless you turn on **Keep running in the tray") in said, said
        assert not page.errors, page.errors
    finally:
        page.close()


def test_in_arabic(ui, tmp_path):  # noqa: F811
    language.save("ar")
    page = _open(ui, tmp_path, (390, 844), system="X11; Linux x86_64")
    try:
        got = page.js(ROW)
        assert "Haskap عند تسجيل دخولي" in got["text"] and page.js("return document.documentElement.dir") == "rtl", got
        assert page.js(WIDE) <= 1
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        _shot(page, "app-390-arabic-dark.png")
        assert not page.errors, page.errors
    finally:
        page.close()
