# tests/desktop_tools/test_open_in_browser.py
# Purpose: The desktop app's "open as a link" surfaces stay in step: the Settings
#   card opens exactly the fixed action address the Electron host's policy allows,
#   the card appears only behind a desktop host, and the host menu offers the same
#   trusted loopback origin.
# Used by: pytest (scripts/run_tests.py collects it).

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_settings_card_opens_exactly_the_hosts_allowed_action():
    page = (ROOT / "harness/ui/page/system_settings.js").read_text(encoding="utf-8")
    index = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8")
    policy = (ROOT / "desktop/electron/policy.cjs").read_text(encoding="utf-8")
    main = (ROOT / "desktop/electron/main.cjs").read_text(encoding="utf-8")
    # "Open in your browser" lives in Settings → Access & devices (index.html drawAccess): it
    # appears only behind a desktop host and opens the fixed action address.
    assert "meta.desktop_host" in index
    assert "requestDesktopAction('haskap://app/open-browser')" in index
    # requestDesktopAction (system_settings.js) opens the action in a new tab.
    assert "link.target = '_blank'" in page
    # The host policy allows that address as-is: host 'app', path '/open-browser',
    # no query, no fragment (the full allowed set is pinned by the parity test below).
    assert "hostname!=='app'" in policy
    assert "pathname==='/open-browser'&&!url.search" in policy
    # The host menu opens the trusted workspace origin, and the card names the
    # browser's separate sign-in so the link is never confusing (its row's words since the
    # Settings rebuild, cf143f62).
    assert "'Open workspace in browser'" in main
    assert "'Copy workspace address'" in main
    assert "The browser signs in on its own." in index


def test_the_page_never_opens_wider_addresses():
    page = (ROOT / "harness/ui/page/system_settings.js").read_text(encoding="utf-8")
    index = (ROOT / "harness/ui/index.html").read_text(encoding="utf-8")
    updates = (ROOT / "harness/ui/page/updates.js").read_text(encoding="utf-8")
    notes = (ROOT / "harness/ui/page/notifications.js").read_text(encoding="utf-8")
    policy = (ROOT / "desktop/electron/policy.cjs").read_text(encoding="utf-8")
    # Only the fixed action addresses are opened, and the host policy allows exactly
    # the same set: open-browser (Access & devices), the Claude sign-in terminal (the Claude
    # card, claudeTerminal: on its first click and on Open the terminal again),
    # update/update-check (the update card), notify/tray/login (notifications), and the two
    # removal modes (System).
    import re
    # index.html opens the Claude sign-in terminal (twice: Sign in, and its retry) and
    # Access & devices' open-browser address, nothing else, each bare.
    assert re.findall(r"requestDesktopAction\('([^']+)'", index) == [
        "haskap://app/claude-signin", "haskap://app/claude-signin", "haskap://app/open-browser"]
    assert "pathname==='/claude-signin'&&!url.search" in policy
    # The update card asks the host to install its verified update, or to look again.
    assert re.findall(r"requestDesktopAction\('([^']+)'", updates) == [
        "haskap://app/update", "haskap://app/update-check"]
    # system_settings.js opens only the removal address, one fixed template over its two modes.
    opened = re.findall(r"requestDesktopAction\('([^']+)'", page)
    assert opened == ["haskap://app/remove?mode="]
    # The two modes, each on its own button of the Remove Haskap row (Keep data, Remove data
    # too) since the Settings rebuild (cf143f62).
    assert "[['app', keep], ['all', all]]" in page
    assert "'Remove Haskap, keep its data'" in page and "'Remove Haskap and its local data'" in page
    for mode in ("app", "all"):
        assert f"params[0][1]==='{mode}'" in policy, mode
    # Direct removal buttons appear for every desktop host (macOS, Linux and the
    # Windows container, whose app drives its registered uninstaller); only a
    # source checkout keeps the downloadable-helper flow.
    assert "if (desktopHost) {" in page
    assert "removal-helper" in page, "a source checkout keeps the helper flow"
    # Parity: every action the page can ask for (requestDesktopAction, plus the
    # notifications page's direct window.open of its two fixed addresses) is one the
    # host policy allows, and the policy allows no action the page never asks for.
    asked = set()
    for src in (index, page, updates):
        asked |= set(re.findall(r"requestDesktopAction\('haskap://app/([a-z-]+)", src))
    asked |= set(re.findall(r"\('haskap://app/([a-z-]+)\?", notes))
    allowed = set(re.findall(r"url\.pathname==='/([a-z-]+)'", policy))
    assert asked == allowed, (sorted(asked), sorted(allowed))


def test_the_native_linux_desktop_is_a_desktop_host():
    from harness import desktop_host

    assert desktop_host.describe({}, "linux") is None, "a plain checkout keeps Linux text"
    on = desktop_host.describe({"HASKAP_LINUX_DESKTOP": "1"}, "linux")
    assert on["kind"] == "native-linux"
    assert "Backend menu" in on["actions"]["stop"]
    assert "Backend menu" in on["actions"]["link"]
    # The flag names no other host, and a container always wins over it.
    assert desktop_host.kind({"HASKAP_LINUX_DESKTOP": "1"}, "darwin") is None
    assert desktop_host.kind({"HASKAP_LINUX_DESKTOP": "1"}, "win32") is None
    assert desktop_host.kind(
        {"HASKAP_LINUX_DESKTOP": "1", "HASKAP_DESKTOP_CONTAINER": "1"}, "linux") == "container"


def test_linux_ui_metadata_recognizes_the_launchers_desktop_flag(monkeypatch):
    from harness.runtime import desktop_host

    monkeypatch.setattr(desktop_host.sys, "platform", "linux")
    monkeypatch.delenv(desktop_host.NATIVE_ENV, raising=False)
    monkeypatch.delenv(desktop_host.CONTAINER_ENV, raising=False)
    monkeypatch.setenv(desktop_host.LINUX_ENV, "1")
    assert desktop_host.kind() == "native-linux"
    assert desktop_host.client_origin(18774) == "http://127.0.0.1:18774"
    assert desktop_host.client_origin(0) == ""
    assert desktop_host.remote_access_unavailable() == "", "Linux keeps native gateway support"
    monkeypatch.setenv(desktop_host.CONTAINER_ENV, "1")
    assert desktop_host.kind() == "container"
    monkeypatch.delenv(desktop_host.CONTAINER_ENV)
    monkeypatch.setattr(desktop_host.sys, "platform", "darwin")
    assert desktop_host.kind() == ""
