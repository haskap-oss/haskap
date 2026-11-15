# tests/providers/test_connection_switch_ui.py
# Purpose: Checks the "Use this connection" switch on every connection card
#   through the real page, and the backup in use shown in the team on the setup
#   page.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/providers/test_card_details_ui.py and
#   tests/providers/test_availability_routing_ui.py import its key,
#   providers_page and wait_switch helpers.
#
# Every one of the seven connection cards has a switch with its actions: a real
# switch (role=switch, aria-checked), operable with the mouse, Space and Enter,
# tall enough to touch, on desktop and phone. A subscription's switch and its
# provider's API switch never move together, and the GLM Coding Plan (its
# provider's only connection) moves alone. The setup page says which backup an
# agent uses while a connection is off, and what to do when none of its list
# can be used. The server runs in this process on the stand-ins; nothing
# reaches a provider. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import hashlib

import pytest

from harness.providers import accounts
from harness.runtime import agent_profiles as ap
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import (
    CONNECTIONS,
    _api,
    _connect,
    _open,
    _save_profiles,
    _task,
    world,  # noqa: F401 - the fixture
)
from tests.support import signin
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")]

SHOTS = shots_folder("connection-switch-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
# The GLM card is the GLM Coding Plan alone (the GLM API is no longer supported).
ROUTES = ["claude-code", "anthropic", "chatgpt", "openai", "openrouter", "kimi-code", "kimi", "glm-coding",
          "local"]
PAIRS = [("claude-code", "anthropic"), ("chatgpt", "openai"), ("kimi-code", "kimi")]


# Saves a screenshot after scrolling the element with id `target` into view,
# when SHOTS names a folder; otherwise does nothing.
def shot(page, name, target):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.getElementById('{target}')?.scrollIntoView({{block: 'start'}});"
            " await new Promise(r => setTimeout(r, 500)); return 1")
    page.shot(SHOTS / name)


# Opens the Model providers settings signed in at the given size and waits for
# every connection's switch (one per connection drawn); returns the page.
def providers_page(w, tmp_path, size="desktop", name="chrome"):
    from tests.support.browser import Page

    width, h = SIZES[size]
    page = Page(tmp_path / name, width=width, height=h)
    signin.open_signed_in(page, w, "/#settings/providers")
    page.js("await until(() => { const n = document.querySelectorAll('[data-part=provider-route]').length;"
            " return n > 1 && document.querySelectorAll('#provider-cards button[role=switch]').length === n }, 30000); return 1")
    return page


# Returns each switch's state, label, whether it sits in the card's actions
# row, its size and position, and the card it is on, by route id.
def switches(page) -> dict:
    return page.js("""const out = {};
        for (const b of document.querySelectorAll('#provider-cards button[role=switch]')) {
          const r = b.getBoundingClientRect();
          out[b.id.slice(4)] = {on: b.getAttribute('aria-checked'), label: b.innerText.trim(),
            row: !!b.closest('.pactions'), h: r.height, w: r.width, right: r.right, vw: innerWidth,
            route: b.closest('[data-part=provider-route]').id.slice(6)}; }
        return out""")


# Sends a key down and key up for Enter, Space or Tab through the DevTools
# protocol.
def key(page, name):
    codes = {"Enter": ("Enter", 13, "\r"), " ": ("Space", 32, " "), "Tab": ("Tab", 9, "")}
    code, vk, text = codes[name]
    extra = {"text": text} if text else {}
    page.call("Input.dispatchKeyEvent", type="keyDown", key=name, code=code, windowsVirtualKeyCode=vk, **extra)
    page.call("Input.dispatchKeyEvent", type="keyUp", key=name, code=code, windowsVirtualKeyCode=vk)


# Waits until the route's switch reads `on` and is enabled again.
def wait_switch(page, route, on: bool):
    page.js(f"await until(() => document.getElementById('use-{route}')?.getAttribute('aria-checked') === '{str(on).lower()}'"
            f" && !document.getElementById('use-{route}').disabled); return 1")


# ------------------------------------------------------------------ the cards

# On desktop and phone every card has its own enabled switch labelled "Use this
# connection" in its actions row, at least 44 px tall and inside the viewport;
# turning off Claude Code leaves the Anthropic API on, says so in the lower-right
# toast (never beside the switch, so nothing around it moves), and the page shows no
# technical text.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_every_connection_card_has_its_own_switch_with_its_actions(world, tmp_path, size):  # noqa: F811
    _connect(world, "glm-coding")
    page = providers_page(world, tmp_path, size)
    try:
        before = switches(page)
        boxes = ("const b = document.getElementById('use-box-claude-code').getBoundingClientRect(),"
                 " c = document.getElementById('route-claude-code').getBoundingClientRect();"
                 " return [b.width, b.height, c.height]")
        shape = page.js(boxes)
        page.click("#use-claude-code")
        wait_switch(page, "claude-code", False)
        after = switches(page)
        note = page.js("return document.getElementById('use-box-claude-code').innerText")
        moved = page.js(boxes)
        toast = page.js("await until(() => document.querySelector('#toasts [data-part=custom-note]'), 5000);"
                        " return document.querySelector('#toasts [data-part=custom-note]').innerText")
        technical = page.js("return document.getElementById('provider-cards').innerText")
        shot(page, f"switch-claude-off-{size}.png", "provider-anthropic")
        page.click("#use-glm-coding")
        wait_switch(page, "glm-coding", False)
        shot(page, f"switch-glm-coding-off-{size}.png", "provider-glm")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert sorted(before) == sorted(ROUTES)
    for r, s in before.items():
        assert s["on"] == "true" and s["label"] == "Use this connection" and s["row"], (r, s)
        assert s["route"] == r, "each switch sits on its own connection's card"
        assert s["h"] >= 44, (r, s["h"])                    # a touch target
        assert s["right"] <= s["vw"] + 1, (r, s)            # nothing off the side
    assert after["claude-code"]["on"] == "false" and after["anthropic"]["on"] == "true"
    assert {r: s["on"] for r, s in after.items() if r != "claude-code"} == {r: "true" for r in ROUTES if r != "claude-code"}
    assert note.strip() == "Use this connection", note
    assert moved == shape, ("the switch's box or its card changed size", shape, moved)
    assert toast.startswith("Connection disabled."), toast
    perms = accounts.permissions()
    assert perms == {"claude-code": False, "glm-coding": False}
    for gone in ("_API_KEY", "XDG_", "/home/", "/tmp/", ".env", "Technical information"):
        assert gone not in technical, gone


# For each subscription and API pair, turning one off never moves the other,
# in either order, and the GLM Coding Plan turns off and on alone; all
# switches end on.
def test_the_three_subscription_and_api_pairs_never_move_together_and_the_coding_plan_moves_alone(world, tmp_path):  # noqa: F811
    page = providers_page(world, tmp_path)
    try:
        seen = []
        for sub, api in PAIRS:
            page.click(f"#use-{sub}")
            wait_switch(page, sub, False)
            s = switches(page)
            seen.append((sub, s[sub]["on"], api, s[api]["on"], dict(accounts.permissions())))
            page.click(f"#use-{api}")
            wait_switch(page, api, False)
            page.click(f"#use-{sub}")
            wait_switch(page, sub, True)
            s = switches(page)
            seen.append((sub, s[sub]["on"], api, s[api]["on"], dict(accounts.permissions())))
            page.click(f"#use-{api}")
            wait_switch(page, api, True)
        # The GLM Coding Plan has no API beside it: off and on, it moves alone.
        page.click("#use-glm-coding")
        wait_switch(page, "glm-coding", False)
        alone = ({r: s["on"] for r, s in switches(page).items()}, dict(accounts.permissions()))
        page.click("#use-glm-coding")
        wait_switch(page, "glm-coding", True)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert alone[0] == {r: "false" if r == "glm-coding" else "true" for r in ROUTES}, alone
    assert alone[1].get("glm-coding") is False and not any(v is False for r, v in alone[1].items() if r != "glm-coding"), alone
    for i, (sub, api) in enumerate(PAIRS):
        assert seen[2 * i][:4] == (sub, "false", api, "true")
        assert seen[2 * i][4].get(sub) is False and seen[2 * i][4].get(api, True) is True
        assert seen[2 * i + 1][:4] == (sub, "true", api, "false")
        assert seen[2 * i + 1][4].get(sub) is True and seen[2 * i + 1][4].get(api) is False
    assert all(v for v in accounts.permissions().values()), "all back on"


# The switch is reached with Tab with a visible focus ring, Space turns it off
# and Enter back on, with focus staying on it.
def test_the_switch_works_from_the_keyboard_alone(world, tmp_path):  # noqa: F811
    page = providers_page(world, tmp_path)
    try:
        # Reached with Tab from the control before it, like any other control.
        page.js("""const b = document.getElementById('use-openai');
            const all = [...document.querySelectorAll('#provider-cards button, #provider-cards a[href], #provider-cards input')]
              .filter(e => !e.disabled && e.offsetParent !== null);
            all[all.indexOf(b) - 1].focus(); return 1""")
        key(page, "Tab")
        reached = page.js("return document.activeElement.id")
        ring = page.js("const s = getComputedStyle(document.activeElement); return [s.outlineStyle, s.outlineWidth]")
        key(page, " ")
        wait_switch(page, "openai", False)
        after_space = (page.js("return document.activeElement.id"), accounts.permissions().get("openai"))
        shot(page, "switch-keyboard-focus-off.png", "provider-openai")
        key(page, "Enter")
        wait_switch(page, "openai", True)
        after_enter = (page.js("return document.activeElement.id"), accounts.permissions().get("openai"))
        assert not page.errors, page.errors
    finally:
        page.close()
    assert reached == "use-openai"
    assert ring[0] != "none" and ring[1] != "0px", "focus is shown"
    assert after_space == ("use-openai", False), "Space turns it off and focus stays on it"
    assert after_enter == ("use-openai", True), "Enter turns it back on"


# ------------------------------------------------------------------ the setup page

# With the GLM Coding Plan off, the team marks the Kimi Platform backup as in
# use with the primary listed first as Unavailable, and the turned-off
# connection is said once above the team; with Kimi Platform off too, the agent
# says it cannot start, links to turn GLM back on (opening the focused switch
# from the keyboard) and to its Agent profiles, and saved profiles are never
# rewritten.
@pytest.mark.usefixtures("web_search_on")
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_the_team_says_which_backup_is_used_while_a_connection_is_off(world, tmp_path, size):  # noqa: F811
    _connect(world, *CONNECTIONS)
    _save_profiles(world)
    saved = hashlib.sha256(ap._path().read_bytes()).hexdigest()
    sid = _task(world)
    assert _api(world, "POST", "/api/providers/glm-coding/switch", {"on": False})[0] == 200
    page = _open(world, tmp_path, size, sid)
    try:
        note = page.js("""const n = document.querySelector('[data-part=agent-chain] [data-part=in-use-tag]');
            const card = n && n.closest('[data-part=agent-card]'), agent = n && n.closest('li[data-agent]').dataset.agent;
            return n ? {used: n.closest('dd').innerText, card: agent,
                        at: [...card.querySelectorAll('[data-part=agent-chain] dd')].findIndex(d => d.contains(n)),
                        text: card.innerText, spend: card.querySelectorAll('#effective-' + agent + ' #effective-spend-' + agent).length,
                        route: card.querySelector('[data-part=agent-chain]').innerText,
                        conn: (document.getElementById('connection-problems') || {}).innerText || ''} : null""")
        primary = (note or {}).get("route", "")
        shot(page, f"setup-effective-backup-{size}.png", f"agent-{note['card']}" if note else "team")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert note is not None
    # The backup in use is marked on its own line; the primary's reason is said
    # once in the agent's card; the paid backup's approval is the allowance section's.
    assert " ".join(note["used"].split()).startswith("Kimi K3 · Kimi Platform") and note["at"] == 1, note
    # (The connection turned off is said once, above the team, with the
    # agents that need it; the card does not repeat it.)
    assert " ".join(note["text"].split()).lower().count("turned off") == 0 and note["spend"] == 0, note
    assert "Turn " in note["conn"] and "back on" in note["conn"], note
    # The saved order is as saved: the primary is still listed first, said Unavailable.
    assert primary.index("Primary") < primary.index("Backup 1") and "Unavailable" in primary
    # Nothing left: Start says so, and the agent's card has the ways to fix it.
    assert _api(world, "POST", "/api/providers/kimi/switch", {"on": False})[0] == 200
    page = _open(world, tmp_path, size, sid, name="chrome2")
    try:
        blocked = page.js("""const n = document.querySelector('[data-part=agent-blocked]');
            return n ? {id: n.id, text: n.innerText, card: n.closest('li[data-agent]').id,
                        start: document.getElementById('start-blocked').innerText,
                        links: [...n.querySelectorAll('a')].map(a => [a.innerText, a.getAttribute('href')])} : null""")
        shot(page, f"setup-no-route-{size}.png", blocked["card"] if blocked else "team")
        # The first link, followed from the keyboard, opens the connection with its switch focused.
        page.js("document.querySelector('[data-part=agent-blocked] a').focus(); return 1")
        key(page, "Enter")
        page.js("await until(() => document.activeElement && document.activeElement.id === 'use-glm-coding', 30000); return 1")
        landed = page.js("return document.activeElement.getAttribute('aria-checked')")
        assert not page.errors, page.errors
    finally:
        page.close()
    # Why it cannot start is said once, as Start's reason; the card keeps the ways to fix it.
    assert blocked is not None and "cannot start" in blocked["start"].lower(), blocked
    assert "cannot start" not in blocked["text"].lower(), blocked
    assert blocked["links"][0] == ["Turn GLM Coding Plan back on", "#settings/models/glm-coding"]
    assert ["Agent profiles", "#agent-profiles/builder"] in blocked["links"] or any(
        h.startswith("#agent-profiles/") for _, h in blocked["links"])
    assert landed == "false"
    for r in ("glm-coding", "kimi"):
        assert _api(world, "POST", f"/api/providers/{r}/switch", {"on": True})[0] == 200
    assert hashlib.sha256(ap._path().read_bytes()).hexdigest() == saved, "profiles never rewritten"
