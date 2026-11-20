# tests/providers/test_connection_switch_ui.py
# Purpose: Checks the "Use this connection" switch on every connection card
#   through the real page, and the backup in use shown in the team on the setup
#   page.
# Used by: pytest (scripts/run_tests.py collects it);
#   tests/providers/test_card_details_ui.py and
#   tests/providers/test_availability_routing_ui.py import its key,
#   providers_page and wait_switch helpers.
#
# Every connected row in Settings, Models has its own switch on its line: a real
# switch (role=switch, aria-checked), operable with the mouse, Space and Enter,
# tall enough to touch, on desktop and phone. A subscription's switch and its
# provider's API switch never move together (test_connection_switch.py), and the GLM Coding Plan (its
# provider's only connection) moves alone. The setup page says which backup an
# agent uses while a connection is off, and what to do when none of its list
# can be used. The server runs in this process on the stand-ins; nothing
# reaches a provider. HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import pytest

from harness.providers import accounts
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.planning.test_team_tree_ui import (
    _connect,
    world,  # noqa: F401 - the fixture
)
from tests.support import signin
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")]

SHOTS = shots_folder("connection-switch-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
# The connections connected here (keys): each a row in Connected, with its own switch. A
# subscription's sign-in is not made in these tests: a connection not connected has no switch
# (it is in Connect another); tests/providers/test_connection_switch.py holds each pair apart.
ROUTES = ["anthropic", "openai", "kimi", "glm-coding"]


# Saves a screenshot after scrolling the element with id `target` into view,
# when SHOTS names a folder; otherwise does nothing.
def shot(page, name, target):
    if not SHOTS.name:
        return
    SHOTS.mkdir(parents=True, exist_ok=True)
    page.js(f"document.getElementById('{target}')?.scrollIntoView({{block: 'start'}});"
            " await new Promise(r => setTimeout(r, 500)); return 1")
    page.shot(SHOTS / name)


# Opens Settings, Models signed in at the given size and waits for every connected row's
# switch (one per row); returns the page.
def providers_page(w, tmp_path, size="desktop", name="chrome"):
    from tests.support.browser import Page

    width, h = SIZES[size]
    page = Page(tmp_path / name, width=width, height=h)
    signin.open_signed_in(page, w, "/#settings/providers")
    page.js("await until(() => { const n = document.querySelectorAll('#provider-cards > [data-part=provider-route]').length;"
            " return n > 1 && document.querySelectorAll('#provider-cards button[role=switch]').length === n }, 30000); return 1")
    return page


# Returns each switch's state, name, whether it sits in its row's head, its size and position,
# and the row it is on, by route id.
def switches(page) -> dict:
    return page.js("""const out = {};
        for (const b of document.querySelectorAll('#provider-cards button[role=switch]')) {
          const r = b.getBoundingClientRect();
          out[b.id.slice(4)] = {on: b.getAttribute('aria-checked'), label: b.getAttribute('aria-label'),
            row: !!b.closest('.set-fold-head'), h: r.height, w: r.width, right: r.right, vw: innerWidth,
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

# On desktop and phone every connected row has its own enabled switch, named for its connection,
# on its row's line, inside the viewport and big enough to touch; turning off the Anthropic API
# leaves OpenAI on, says so in the lower-right toast (never beside the switch, so nothing around
# it moves), the row stays as it was (closed), and the page shows no technical text. A
# connection not connected has no switch.
@pytest.mark.parametrize("size", ["desktop", "phone"])
def test_every_connection_card_has_its_own_switch_with_its_actions(world, tmp_path, size):  # noqa: F811
    _connect(world, "glm-coding", "kimi")
    page = providers_page(world, tmp_path, size)
    try:
        before = switches(page)
        unconnected = page.js("return [...document.querySelectorAll('#provider-connect [role=switch]')].length")
        boxes = ("const b = document.getElementById('use-box-anthropic').getBoundingClientRect(),"
                 " c = document.getElementById('route-anthropic').getBoundingClientRect();"
                 " return [b.width, b.height, c.height]")
        shape = page.js(boxes)
        page.click("#use-anthropic")
        wait_switch(page, "anthropic", False)
        after = switches(page)
        note = page.js("return document.getElementById('use-box-anthropic').innerText")
        moved = page.js(boxes)
        toast = page.js("await until(() => document.querySelector('#toasts [data-part=custom-note]'), 5000);"
                        " return document.querySelector('#toasts [data-part=custom-note]').innerText")
        technical = page.js("return document.querySelector('[data-part=settings-body]').innerText")
        shot(page, f"switch-anthropic-off-{size}.png", "models-connected")
        page.click("#use-glm-coding")
        wait_switch(page, "glm-coding", False)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert sorted(before) == sorted(ROUTES) and unconnected == 0
    for r, s in before.items():
        assert s["on"] == "true" and s["label"].startswith("Use ") and s["row"], (r, s)
        assert s["route"] == r, "each switch sits on its own connection's row"
        assert s["h"] >= 34, (r, s["h"])                    # a touch target
        assert s["right"] <= s["vw"] + 1, (r, s)            # nothing off the side
    assert after["anthropic"]["on"] == "false" and after["openai"]["on"] == "true"
    assert {r: s["on"] for r, s in after.items() if r != "anthropic"} == {r: "true" for r in ROUTES if r != "anthropic"}
    assert note.strip() == "", note
    assert moved == shape, ("the switch's box or its row changed size", shape, moved)
    assert toast.startswith("Connection disabled."), toast
    perms = accounts.permissions()
    assert perms == {"anthropic": False, "glm-coding": False}
    for gone in ("_API_KEY", "XDG_", "/home/", "/tmp/", ".env", "Technical information"):
        assert gone not in technical, gone


# Turning one connection off never moves another, in either order, and the GLM Coding Plan
# turns off and on alone; all switches end on.
def test_the_three_subscription_and_api_pairs_never_move_together_and_the_coding_plan_moves_alone(world, tmp_path):  # noqa: F811
    _connect(world, "glm-coding", "kimi")
    page = providers_page(world, tmp_path)
    try:
        seen = []
        for one, other in (("anthropic", "openai"), ("kimi", "glm-coding")):
            page.click(f"#use-{one}")
            wait_switch(page, one, False)
            s = switches(page)
            seen.append((s[one]["on"], s[other]["on"]))
            page.click(f"#use-{other}")
            wait_switch(page, other, False)
            page.click(f"#use-{one}")
            wait_switch(page, one, True)
            s = switches(page)
            seen.append((s[one]["on"], s[other]["on"]))
            page.click(f"#use-{other}")
            wait_switch(page, other, True)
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
    assert seen == [("false", "true"), ("true", "false")] * 2, seen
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
        shot(page, "switch-keyboard-focus-off.png", "models-connected")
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

