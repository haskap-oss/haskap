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
    policy = (ROOT / "desktop/electron/policy.cjs").read_text(encoding="utf-8")
    main = (ROOT / "desktop/electron/main.cjs").read_text(encoding="utf-8")
    # The card appears only behind a desktop host and opens the fixed action address.
    assert "meta.desktop_host" in page
    assert "window.open('haskap://app/open-browser', '_blank')" in page
    # The host policy allows exactly that address: host 'app', path '/open-browser',
    # no query, no fragment, and nothing else.
    assert "hostname!=='app'" in policy
    assert "pathname==='/open-browser'&&!url.search" in policy
    # The host menu opens the trusted workspace origin, and the card names the
    # browser's separate sign-in so the link is never confusing.
    assert "'Open workspace in browser'" in main
    assert "'Copy workspace address'" in main
    assert "The browser keeps its own sign-in" in page


def test_the_page_never_opens_wider_addresses():
    page = (ROOT / "harness/ui/page/system_settings.js").read_text(encoding="utf-8")
    policy = (ROOT / "desktop/electron/policy.cjs").read_text(encoding="utf-8")
    # Only the fixed action addresses are opened, and the host policy allows exactly
    # the same set: open-browser plus the two removal modes behind the direct hosts.
    import re
    opened = re.findall(r"window\.open\('([^']+)'", page)
    # The open-browser address is literal; the removal address is one fixed template
    # over the two looped modes ('app', 'all').
    assert opened == ["haskap://app/open-browser", "haskap://app/remove?mode="]
    assert "[['app','Remove app · keep data'], ['all','Remove app and local data']]" in page
    for mode in ("app", "all"):
        assert f"params[0][1]==='{mode}'" in policy, mode
    # Direct removal buttons appear only for the macOS/Linux desktop hosts; the
    # Windows container gets native-uninstaller guidance and no download.
    assert "desktopHost === 'native-macos' || desktopHost === 'native-linux'" in page
    assert "desktopHost === 'container'" in page
    assert "removal-helper" in page, "a source checkout keeps the helper flow"


def test_the_native_linux_desktop_is_a_desktop_host():
    import os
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
