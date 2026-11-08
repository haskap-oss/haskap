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
    # Only the one fixed address is opened by the System page.
    import re
    opened = re.findall(r"window\.open\('([^']+)'", page)
    assert opened == ["haskap://app/open-browser"]
