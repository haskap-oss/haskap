# tests/subscriptions/test_provider_policy_ui.py
# Purpose: Checks the provider rules (docs/models/providers-policy.md,
#   harness.providers.route_policy) as a person meets them on the real page at desktop
#   and phone widths, with no rule lifted.
# Used by: pytest (scripts/run_tests.py collects it).
# Claude: Sign in with Claude shows Claude Code's own command for a terminal on the
# execution computer, the reason and a Why link to Help; no code field, no sign-in page
# link, and no Claude Code process started by the page. Once Claude Code is signed in
# (the same command, run in its sandbox against Anthropic's stand-in), Check sign-in
# shows the account and the route is Available. Kimi Code with only a membership key:
# Unavailable with "Not available in Haskap", the key kept and said to be unused, no
# field to enter another, and Help's answer on which connections Haskap can use. The GLM
# Coding Plan: Available as soon as its key is saved, with one Warning on its card and
# nothing to acknowledge. HASKAP_TEST_SHOTS names a folder for screenshots of each step.

from __future__ import annotations

import pytest

from harness.providers import route_policy
from harness.runtime import provider_keys
from harness.subscription import claude_signin as si
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.claude_fixture import needs_claude
from tests.support.limit_world import KIMI_KEY
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("provider-policy-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}


# Autouse fixture: removes HASKAP_POLICY_LIFT so every provider rule applies.
@pytest.fixture(autouse=True)
def _no_lift(monkeypatch):
    monkeypatch.delenv("HASKAP_POLICY_LIFT", raising=False)


# Saves a screenshot scrolled to target when a shots folder is set.
def _shot(page, name: str, target: str) -> None:
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.getElementById('{target}').scrollIntoView({{block: 'start'}});"
            " await new Promise(r => setTimeout(r, 300)); return 1")
    page.shot(SHOTS / name)


# Opens the signed-in page at hash_ in a browser of the given size and waits for the
# element wait.
# Returns: The Page.
def _open(journey, tmp_path, size, hash_, wait):
    from tests.support.browser import Page

    w, h = SIZES[size]
    page = Page(tmp_path / f"chrome-{size}", width=w, height=h)
    signin.open_signed_in(page, journey, hash_)
    page.js(f"await until(() => document.getElementById('{wait}'), 30000); return 1")
    return page


# Asserts nothing on the page or in the card is wider than the window.
def _fits(page, card: str) -> None:
    m = page.js(f"""const c = document.getElementById('{card}');
        return {{doc: document.documentElement.scrollWidth, win: innerWidth,
                 wide: [...c.querySelectorAll('*')].filter(e => e.getBoundingClientRect().right > innerWidth + 1)
                        .map(e => e.id || e.tagName).slice(0, 5)}}""")
    assert m["doc"] <= m["win"] and not m["wide"], m


# Checks that Sign in with Claude shows Claude Code's terminal command, the rule's
# reason and Help link, no code field or page link, starts nothing, and that Check
# sign-in shows Unavailable before and Available after Claude Code signs in.
@pytest.mark.toolchain
@needs_claude()
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_claude_sign_in_is_claude_codes_own_in_a_terminal(claude, journey, tmp_path, size):
    page = _open(journey, tmp_path, size, "/#settings/providers/claude-code", "claude-connect")
    try:
        page.click("#claude-connect")
        box = page.js("""const b = await until(() => document.getElementById('claude-terminal'), 15000);
            return {text: b.innerText, cmd: document.getElementById('claude-terminal-cmd').innerText,
                    why: [...b.querySelectorAll('a.help-link')].map(a => a.getAttribute('href')),
                    open: !!document.getElementById('claude-open'),
                    field: !!document.getElementById('claude-code'),
                    expanded: document.getElementById('claude-connect').getAttribute('aria-expanded')}""")
        assert "auth login --claudeai" in box["cmd"] and "CLAUDE_CONFIG_DIR=" in box["cmd"]
        assert box["cmd"] == si.terminal_command()
        rule = route_policy.restriction("claude-code", route_policy.SIGNIN_RELAY)
        assert rule.reason in box["text"] and box["why"] == ["#help/providers"]
        assert not box["open"] and not box["field"], "no sign-in page link and no code field"
        assert box["expanded"] == "true"
        assert si._proc is None and si.view() == {"status": "none"}, "the page started nothing"
        _fits(page, "route-claude-code")
        _shot(page, f"{size}-1-claude-terminal.png", "provider-anthropic")

        # Not signed in yet: Check sign-in says so and changes nothing.
        page.click("#claude-check")
        page.js("await until(() => /not signed in yet/.test(document.getElementById('msg-claude-code').textContent), 30000); return 1")
        assert page.js("return document.getElementById('state-claude-code').innerText") == "Unavailable"

        # The person runs the command; Claude Code signs itself in.
        from tests.support.claude_fixture import sign_in

        sign_in(claude.world)
        page.click("#claude-check")
        page.js("await until(() => document.getElementById('who-claude-code'), 30000); return 1")
        assert page.js("return document.getElementById('state-claude-code').innerText") == "Available"
        _shot(page, f"{size}-2-claude-signed-in.png", "provider-anthropic")
    finally:
        page.close()


# In the desktop app (Electron's user agent, a Linux desktop host): Sign in with Claude asks the
# app to open its terminal (haskap://app/claude-signin, again on each click), says so, keeps the
# command under Run it in a terminal of your own, says nothing while Claude Code is not signed in
# and connects by itself, with no click, once it is.
@pytest.mark.toolchain
@needs_claude()
def test_the_desktop_app_opens_the_sign_in_terminal_and_connects_by_itself(claude, journey, tmp_path):
    page = _open(journey, tmp_path, "desktop", "/#settings/providers/claude-code", "claude-connect")
    try:
        page.js("""Object.defineProperty(navigator, 'userAgent', {get: () => 'Mozilla/5.0 (X11; Linux x86_64) Haskap Electron/40.0.0'});
            claudeDeskKind = 'native-linux'; window.__asked = [];
            requestDesktopAction = a => window.__asked.push(a); return 1""")
        # /api/meta's desktop_host for the Mac app is "native" and for the Windows app
        # "native-windows" (harness.runtime.desktop_host): both open the terminal; the Docker
        # container does only under Windows' user agent, and a browser's empty host never.
        kinds = page.js("""const out = {};
            for (const k of ['native', 'native-windows', 'native-linux', 'container', '']) { claudeDeskKind = k || null; out[k] = await claudeDeskTerminal(); }
            claudeDeskKind = 'native-linux'; return out""")
        assert kinds == {"native": True, "native-windows": True, "native-linux": True, "container": False, "": False}, kinds
        page.click("#claude-connect")
        box = page.js("""const b = await until(() => document.getElementById('claude-terminal'), 15000);
            await new Promise(r => setTimeout(r, 1500));
            return {text: b.innerText, asked: window.__asked.slice(), own: !!b.querySelector('details#claude-terminal-own #claude-terminal-cmd'),
                    shut: !b.querySelector('details#claude-terminal-own').open, msg: document.getElementById('msg-claude-code').textContent}""")
        assert box["asked"] == ["haskap://app/claude-signin"], box
        assert "A terminal opened on Claude Code’s sign-in" in box["text"] and box["own"] and box["shut"], box
        assert "not signed in" not in box["msg"], box
        page.click("#claude-terminal-again")
        page.click("#claude-connect")
        assert page.js("return window.__asked.length") == 3
        assert page.js("return !!document.getElementById('claude-terminal')"), "a second click keeps the box"
        _fits(page, "route-claude-code")
        _shot(page, "desktop-app-claude-terminal.png", "provider-anthropic")

        from tests.support.claude_fixture import sign_in

        sign_in(claude.world)
        page.js("await until(() => document.getElementById('who-claude-code'), 30000); return 1")
        assert page.js("return document.getElementById('state-claude-code').innerText") == "Available"
    finally:
        page.close()


# Checks that a saved Kimi membership key alone leaves the card Unavailable with the
# rule's reason, the key kept and said unused, no field for another key, Continue with
# Kimi offered, and Help's providers section reachable.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_a_kimi_membership_key_alone_is_not_available_in_haskap(journey, tmp_path, size):
    provider_keys.save("kimi-code", KIMI_KEY)
    page = _open(journey, tmp_path, size, "/#settings/providers/kimi-code", "route-kimi-code")
    try:
        card = page.js("""const c = await until(() => document.getElementById('kimi-key-policy'), 15000)
                && document.getElementById('route-kimi-code');
            return {state: document.getElementById('state-kimi-code').innerText,
                    why: document.getElementById('state-why-kimi-code').innerText,
                    key: document.getElementById('kimi-key-policy').innerText,
                    form: !!document.getElementById('kimi-key-body'),
                    connect: !!document.getElementById('kimi-connect'),
                    links: [...c.querySelectorAll('a.help-link')].map(a => a.getAttribute('href'))}""")
        assert card["state"] == "Unavailable" and card["why"].startswith(route_policy.PREFIX.strip())
        assert KIMI_KEY[-4:] in card["key"] and "kept but not used" in card["key"]
        assert route_policy.PREFIX.strip() not in card["key"], "said once, by the connection"
        assert not card["form"], "no field to enter another membership key"
        assert card["connect"], "Continue with Kimi stays the way in"
        assert "#help/providers" in card["links"]
        assert provider_keys.effective_key("kimi-code")[0] == KIMI_KEY
        _fits(page, "route-kimi-code")
        _shot(page, f"{size}-3-kimi-key-restricted.png", "route-kimi-code")

        page.js("[...document.querySelectorAll('#route-kimi-code a.help-link')]"
                ".find(a => a.getAttribute('href') === '#help/providers').click(); return 1")
        # It opens the Model providers section.
        helped = page.js("""await until(() => location.hash === '#help/providers'
                                && document.activeElement && document.activeElement.id === 'help-h-providers', 15000);
            return document.getElementById('help-providers').innerText""")
        assert route_policy.PREFIX.strip().rstrip(':') in helped
        _shot(page, f"{size}-4-help.png", "help-providers")
    finally:
        page.close()


# Checks that the GLM Coding Plan is Available as soon as its key is saved, with one
# plain Warning, a Learn more link to its Help section, nothing to acknowledge, and no
# agent profile changed.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_glm_coding_plan_is_available_at_once_with_its_warning(journey, tmp_path, size,
                                                                   monkeypatch):
    from harness.providers import accounts
    from harness.runtime import agent_profiles as ap
    from harness.subscription import claude_code

    monkeypatch.setattr(claude_code, "installed", lambda: {"version": "t", "home": tmp_path,
                                                           "binary": tmp_path / "claude"})
    key = "0123456789abcdef0123456789abcdef.NoAckUi"
    profiles_before = {p: ap.get(p) and ap.get(p).chain() for p in ("builder", "research")}
    provider_keys.save("glm-coding", key)
    page = _open(journey, tmp_path, size, "/#settings/providers/glm-coding", "warning-glm-coding")
    try:
        card = page.js("""const c = document.getElementById('route-glm-coding'),
                    w = document.getElementById('warning-glm-coding');
            return {state: document.getElementById('state-glm-coding').innerText,
                    warnings: c.querySelectorAll('[data-part=warning]').length,
                    inside: c.contains(w),
                    help: [...w.querySelectorAll('a.help-link')].map(a => a.getAttribute('href')),
                    out: [...w.querySelectorAll('a:not(.help-link)')].map(a => ({href: a.href, target: a.target, rel: a.rel})),
                    asks: [...c.querySelectorAll('button, input[type=checkbox]')]
                          .filter(b => /Acknowledge|Withdraw/.test(b.innerText || '') || b.type === 'checkbox')
                          .map(b => b.id || b.innerText)}""")
        assert card["state"] == "Available"
        assert card["warnings"] == 1 and card["inside"]
        # One plain "Warning:" line: no Help or settings link inside it; the
        # card's Learn more goes to the provider's own Help section.
        assert card["help"] == [] and card["out"] == [], card
        more = page.js("return [...document.querySelectorAll('#route-glm-coding a')]"
                       ".filter(a => a.innerText.trim() === 'Learn more').map(a => a.getAttribute('href'))")
        assert more == ["#help/provider-glm-coding"], more
        assert card["asks"] == [], "nothing to acknowledge"
        assert accounts.routes()["glm-coding"].state == "ready"
        assert "acknowledged" not in accounts._read()
        assert provider_keys.effective_key("glm-coding")[0] == key
        assert {p: ap.get(p) and ap.get(p).chain() for p in ("builder", "research")} == profiles_before
        _fits(page, "route-glm-coding")
        _shot(page, f"{size}-5-glm-available-with-warning.png", "route-glm-coding")
    finally:
        page.close()
