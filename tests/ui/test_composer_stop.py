# tests/ui/test_composer_stop.py
# Purpose: Checks that the composer's corner control is Send, and Stop while the Task
#   Planner's turn runs.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The message goes to Haskap (harness.haskap_agents), whose conversation the composer
# is the chat box of; its client is the stand-in of tests/support/planner_standin.py, which
# holds a turn while the test says and ends it as interrupted when Stop cancels it.
# Through the real page on the stand-ins (tests/support/standin.py) at desktop size
# (1440x900); the working and stopped states are also drawn at phone size and must fit
# (tests/support/phone_layout.py).
# Idle: the up arrow, named "Send", enabled by the usual rules.
# Working, tool activity included: a disc with a stop square in the same frame, named
# "Stop generating"; the disc breathes inside the frame, the square stays put, and there
# is no other Stop on the page.
# Enter in the text box while it works does not stop it.
# Pressed (Space on the focused control, then Enter, Space and a click again): stopping,
# with focus kept, and one stop request.
# Stopped, completed or failed: the round button usable again (Voice while the box is empty,
# the arrow once there is text), with the draft, its attachments and the conversation kept.
# Reduced motion: a still disc; light and dark: the disc and square read.
# HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import threading
import time

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support import phone_layout, planner_standin
from tests.support.shots import shots_folder
from tests.ui.test_ui_conversation import TYPE, _signed_in

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

SHOTS = shots_folder("composer-stop")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}

# What the control is now, as the page shows and names it.
CONTROL = """
    const b = document.getElementById('send'), disc = b.querySelector('.disc');
    const shown = sel => getComputedStyle(b.querySelector(sel)).display !== 'none';
    return {mode: b.dataset.mode, name: b.getAttribute('aria-label'), disabled: b.disabled,
            inert: b.getAttribute('aria-disabled'), focused: document.activeElement === b,
            arrow: shown('.arrow'), stop: shown('.stop'), anim: getComputedStyle(disc).animationName,
            // The text Stop under the message is gone: the composer's is the one.
            others: [...document.querySelectorAll('#thread button')].filter(x => /^stop/i.test(x.textContent.trim())).length
              + document.querySelectorAll('#stop-turn,[data-part=turn-stop]').length};"""

# The disc, the square and the frame over one breath (1.6 s): where each is.
BOXES = """
    const b = document.getElementById('send'), disc = b.querySelector('.disc'), sq = b.querySelector('.square');
    const out = [];
    for (let i = 0; i < 36; i++) {
      const f = b.getBoundingClientRect(), d = disc.getBoundingClientRect(), s = sq.getBoundingClientRect();
      out.push({gap: Math.min(d.left - f.left, d.top - f.top, f.right - d.right, f.bottom - d.bottom),
                inDisc: s.left >= d.left && s.top >= d.top && s.right <= d.right && s.bottom <= d.bottom,
                disc: d.width, square: [s.width, s.height], frame: [f.width, f.height]});
      await new Promise(r => setTimeout(r, 50));
    }
    return out;"""

# Contrast (WCAG) of the disc on the frame, the square on the disc, and the
# frame and the disc on the composer around them, once a theme change's colour
# transition (.16s on buttons) is over.
CONTRAST = """
    await new Promise(r => setTimeout(r, 400));
    const rgb = c => c.match(/[\\d.]+/g).slice(0, 3).map(Number);
    const lum = c => { const v = rgb(c).map(x => x / 255).map(x => x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
      return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]; };
    const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
    const b = document.getElementById('send');
    const frame = getComputedStyle(b).backgroundColor, disc = getComputedStyle(b.querySelector('.disc')).fill,
          square = getComputedStyle(b.querySelector('.square')).fill, box = getComputedStyle(document.getElementById('box')).backgroundColor;
    return {disc_frame: ratio(disc, frame), square_disc: ratio(square, disc),
            frame_box: ratio(frame, box), disc_box: ratio(disc, box),
            dark: matchMedia('(prefers-color-scheme: dark)').matches, frame, disc, square, box};"""


# The control's frame as drawn: its border on each side, against
# the composer around it (WCAG relative luminance), and everything else about
# it that a theme must leave alone. It first waits out the border's .15 s
# transition after a theme or hover change.
FRAME = """
    await new Promise(r => setTimeout(r, 400));
    const rgb = c => c.match(/[\\d.]+/g).slice(0, 3).map(Number);
    const lum = c => { const v = rgb(c).map(x => x / 255).map(x => x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4);
      return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]; };
    const ratio = (a, b) => { const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };
    const b = document.getElementById('send'), s = getComputedStyle(b), r = b.getBoundingClientRect();
    const d = getComputedStyle(b.querySelector('.disc')), box = getComputedStyle(document.getElementById('box')).backgroundColor;
    const sides = ['Top', 'Right', 'Bottom', 'Left'].map(k => s['border' + k + 'Color']);
    return {mode: b.dataset.mode, border: sides, box, contrast: Math.min(...sides.map(c => ratio(c, box))),
            geometry: {size: [r.width, r.height], widths: ['Top', 'Right', 'Bottom', 'Left'].map(k => s['border' + k + 'Width']),
                       radius: s.borderTopLeftRadius, fill: s.backgroundColor, opacity: s.opacity},
            pulse: [d.animationName, d.animationDuration, d.animationIterationCount, d.animationTimingFunction],
            name: b.getAttribute('aria-label')};"""


# Moves the pointer to the centre of the control (on=True) or to the page's top-left
# corner.
def _hover(page, on: bool) -> None:
    x, y = page.js("const r = document.getElementById('send').getBoundingClientRect();"
                   " return [r.left + r.width / 2, r.top + r.height / 2]") if on else (2, 2)
    page.call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)


# Sends a real key press (Space or Enter) through DevTools to whatever has focus.
def _key(page, key: str) -> None:
    vk, code, text = {"Enter": (13, "Enter", "\r"), " ": (32, "Space", " ")}[key]
    page.call("Input.dispatchKeyEvent", type="keyDown", key=key, code=code,
              windowsVirtualKeyCode=vk, text=text)
    page.call("Input.dispatchKeyEvent", type="keyUp", key=key, code=code, windowsVirtualKeyCode=vk)


# Emulates CSS media features, given as keyword arguments with '_' for '-' (e.g.
# prefers_color_scheme="dark").
def _media(page, **features) -> None:
    page.call("Emulation.setEmulatedMedia",
              features=[{"name": k.replace("_", "-"), "value": v} for k, v in features.items()])


# Saves a screenshot of the viewport, or of the element `selector` names with `pad`
# pixels around it, when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str, selector: str | None = None, pad: int = 10) -> None:
    if not SHOTS.name:
        return
    import base64

    SHOTS.mkdir(parents=True, exist_ok=True)
    time.sleep(0.3)
    if selector is None:
        page.shot(SHOTS / name)
        return
    r = page.js(f"const r = document.querySelector('{selector}').getBoundingClientRect();"
                " return [r.left, r.top, r.width, r.height]")
    clip = {"x": max(0, r[0] - pad), "y": max(0, r[1] - pad), "width": r[2] + 2 * pad,
            "height": r[3] + 2 * pad, "scale": 2}
    (SHOTS / name).write_bytes(base64.b64decode(
        page.call("Page.captureScreenshot", clip=clip)["result"]["data"]))


# Wraps Haskap's Stop (harness.haskap_agents.conversation.request_stop) so each stop
# request is recorded and held at `gate` before the real stop runs, so the stopping state can be
# inspected.
# Returns: (calls, gate): the list of conversation ids received and the threading.Event that
# releases them.
def _counted_stop(journey, monkeypatch):
    from harness.haskap_agents import conversation

    real, calls, gate = conversation.request_stop, [], threading.Event()

    # Stand-in request_stop that records the conversation id, waits for the gate (60 s at
    # most), then stops the turn.
    def counted(cid, **kw):
        calls.append(cid)
        gate.wait(60)
        return real(cid, **kw)

    monkeypatch.setattr(conversation, "request_stop", counted)
    return calls, gate


# Returns the conversation with Haskap `cid` as the server has it.
def _view(journey, cid):
    from harness.haskap_agents import planner

    return planner.get(cid)


# Waits until Haskap's conversation is open with its turn running and the control is in
# stop mode.
# Returns: the CONTROL reading of the control at that moment.
def _working(page):
    page.js("await until(() => location.hash.startsWith('#planner/planner-'), 30000);"
            " await until(() => document.querySelector('[data-part=np-messages]'), 30000);"
            " await until(() => document.getElementById('send').dataset.mode === 'stop', 30000); return 1")
    return page.js(CONTROL)


# Send becomes a breathing Stop while the turn works, keeps focus, sends one stop
# however often it is pressed, and turns back into Send with the draft, its file and the
# conversation kept.
# Also covers reduced motion, light and dark contrast, Enter in the text box while
# working, and a retried turn that completes.
@pytest.mark.parametrize("size", ["desktop"])
def test_stop_is_the_composer_s_control_while_the_planner_works_and_is_sent_once(
        journey, tmp_path, monkeypatch, size):
    from tests.support.browser import Page

    calls, gate = _counted_stop(journey, monkeypatch)
    planner = planner_standin.install(monkeypatch)
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        _signed_in(page, journey)
        page.js(TYPE.format(text="'Pagination drops the last partial page.'") + " return 1")
        idle = page.js(CONTROL)
        _shot(page, f"stop-1-idle-{size}-standin.png", "#send")
        _shot(page, f"stop-1-idle-composer-{size}-standin.png", "#composer .box")
        # Sent from the focused control by keyboard (Enter): focus stays on it
        # as it becomes Stop; the turn holds after reading a file.
        planner.holding.set()
        page.js("document.getElementById('send').focus(); return 1")
        _key(page, "Enter")
        working = _working(page)
        sid = page.js("return location.hash.split('/')[1]")
        boxes = page.js(BOXES)
        # Reduced motion: the disc is still.
        _media(page, prefers_reduced_motion="reduce")
        still = {**page.js(CONTROL), "boxes": page.js(BOXES)}
        _media(page, prefers_reduced_motion="no-preference")
        phone_layout.at_phone(page, "the planner working", ("#send",), restore=SIZES[size])
        _shot(page, f"stop-2-working-{size}-standin.png", "#send")
        _shot(page, f"stop-2-working-composer-{size}-standin.png", "#composer .box")
        _shot(page, f"stop-2-working-page-{size}-standin.png")
        light = page.js(CONTRAST)
        _media(page, prefers_color_scheme="dark")
        dark = page.js(CONTRAST)
        _shot(page, f"stop-2-working-dark-{size}-standin.png", "#send")
        _shot(page, f"stop-2-working-dark-composer-{size}-standin.png", "#composer .box")
        _media(page, prefers_color_scheme="light")
        # Typing goes on while it works: Enter in the box does not stop it.
        page.js("document.getElementById('input').focus(); return 1")
        page.type("Also check an empty list.")
        page.press("Enter")
        page.js("await new Promise(r => setTimeout(r, 800)); return 1")   # fixed wait: nothing may happen in it
        after_enter = {**page.js(CONTROL), "box": page.js("return document.getElementById('input').value"),
                       "requests": len(calls)}
        # A file attached to the draft while it works.
        page.js("await addFiles([new File(['empty lists return 0'], 'notes.txt', {type: 'text/plain'})]);"
                " await until(() => [...fileRecs.values()].length && [...fileRecs.values()].every(r => r.state"
                " && r.state !== 'processing'), 90000); return 1")
        # Space on the focused control: stopping, focus kept; pressed again
        # (Enter, Space, a click) nothing more is sent.
        page.js("document.getElementById('send').focus(); return 1")
        _key(page, " ")
        page.js("await until(() => document.getElementById('send').dataset.mode === 'stopping', 5000); return 1")
        stopping = page.js(CONTROL)
        _shot(page, f"stop-3-stopping-{size}-standin.png", "#send")
        _shot(page, f"stop-3-stopping-composer-{size}-standin.png", "#composer .box")
        _key(page, "Enter")
        _key(page, " ")
        page.click("#send")
        page.js("await new Promise(r => setTimeout(r, 800)); return 1")   # fixed wait: nothing may happen in it
        again = {**page.js(CONTROL), "requests": len(calls)}
        gate.set()
        page.js("await until(() => document.getElementById('send').dataset.mode === 'send', 60000);"
                " await until(() => document.getElementById('failed-turn'), 15000); return 1")
        stopped = {**page.js(CONTROL), **page.js("""return {
            box: document.getElementById('input').value,
            files: [...document.querySelectorAll('#files [data-part=attachment] .fname')].map(f => f.textContent),
            mine: [...document.querySelectorAll('[data-part=np-messages] .np-msg[data-who=person]')]
              .map(x => x.querySelector('.np-who').nextSibling.textContent.trim()),
            turn: document.getElementById('failed-turn').dataset.state,
            said: document.getElementById('failed-turn').innerText,
            twice: [...document.querySelectorAll('[data-part=np-messages] .np-msg')]
              .filter(x => /before it answered/.test(x.innerText)).length}""")}
        _shot(page, f"stop-4-stopped-composer-{size}-standin.png", "#composer .box")
        phone_layout.at_phone(page, "a stopped turn", ("#send", "#retry-turn"), restore=SIZES[size])
        turn = _view(journey, sid)["stop"]
        # Tried again, and this time it answers: the arrow comes back.
        page.js("document.getElementById('retry-turn').click();"
                " await until(() => document.getElementById('send').dataset.mode === 'stop', 30000); return 1")
        planner.holding.clear()
        page.js("await until(() => document.querySelector('[data-part=np-messages] .np-msg[data-who=planner]'), 60000);"
                " await until(() => document.getElementById('send').dataset.mode === 'send', 30000); return 1")
        completed = page.js(CONTROL)
        assert not page.errors, page.errors
    finally:
        gate.set()
        planner.holding.clear()
        page.close()
    assert idle == {**idle, "mode": "send", "name": "Send", "disabled": False, "arrow": True,
                    "stop": False, "others": 0}, idle
    assert working == {**working, "mode": "stop", "name": "Stop generating", "disabled": False,
                       "inert": None, "arrow": False, "stop": True, "anim": "stop-breathe",
                       "focused": True, "others": 0}, working
    assert still["mode"] == "stop" and still["anim"] == "none", still
    assert len({b["disc"] for b in still["boxes"]}) == 1, "a still disc"
    assert completed == {**completed, "mode": "send", "name": "Send", "disabled": False,
                         "arrow": True, "stop": False, "others": 0}, completed
    # The same frame, the disc breathing inside it, the square steady and on the disc.
    frames = {tuple(b["frame"]) for b in boxes}
    assert len(frames) == 1 and next(iter(frames))[0] == next(iter(frames))[1] >= 32, boxes
    assert min(b["gap"] for b in boxes) >= 4 and all(b["inDisc"] for b in boxes), boxes
    assert len({tuple(b["square"]) for b in boxes}) == 1 and boxes[0]["square"][0] >= 7, boxes
    assert min(b["disc"] for b in boxes) < 0.9 * max(b["disc"] for b in boxes), "the disc breathes"
    # The disc and square read on the frame, and the control (its frame, or
    # in the dark the light disc in it) stands out from the composer.
    for c in (light, dark):
        assert c["disc_frame"] >= 3 and c["square_disc"] >= 3, c
        assert max(c["frame_box"], c["disc_box"]) >= 3, c
    assert (light["dark"], dark["dark"]) == (False, True)
    assert after_enter["requests"] == 0 and after_enter["mode"] == "stop", after_enter
    assert after_enter["box"] == "Also check an empty list."
    assert stopping == {**stopping, "mode": "stopping", "name": "Stopping…", "inert": "true",
                        "focused": True, "stop": True}, stopping
    assert again["requests"] == 1 and again["mode"] == "stopping", again
    # Stopped: the arrow, focus where it was, the draft and its file kept,
    # and the turn said as stopped.
    assert stopped == {**stopped, "mode": "send", "name": "Send", "inert": None, "disabled": False,
                       "focused": True, "arrow": True, "stop": False, "others": 0}, stopped
    assert stopped["box"] == "Also check an empty list." and stopped["files"] == ["notes.txt"], stopped
    assert stopped["mine"] == ["Pagination drops the last partial page."], stopped
    assert stopped["turn"] == "stopped" and "stopped Haskap’s turn before it answered" in stopped["said"], stopped
    assert stopped["twice"] == 0, "the stopped turn is said once, by its card, not again as a message"
    assert (turn["kind"], turn["sent"]) == ("stopped", True), turn
    assert turn["prompt"].endswith("Pagination drops the last partial page.")
    assert len(calls) == 1 and planner.texts[-1] == planner.texts[0]


# A turn that fails passes through stop mode and leaves the control as an enabled Send
# arrow.
def test_a_failed_turn_brings_the_arrow_back(journey, tmp_path, monkeypatch):
    from tests.support.browser import Page

    planner = planner_standin.install(monkeypatch)
    planner.failing, planner.delay = True, 2.0     # a turn that works a moment, then fails
    page = Page(tmp_path / "chrome", *SIZES["desktop"])
    try:
        _signed_in(page, journey)
        # Every state the control passes through, recorded as it changes.
        page.js("window.__modes = []; new MutationObserver(() => { const m = document.getElementById('send').dataset.mode;"
                " if (window.__modes[window.__modes.length - 1] !== m) window.__modes.push(m); })"
                ".observe(document.getElementById('send'), {attributes: true}); return 1")
        page.js(TYPE.format(text="'Pagination drops the last partial page.'")
                + " document.getElementById('send').click(); return 1")
        failed = page.js("await until(() => document.getElementById('failed-turn'), 60000);"
                         " await until(() => !['stop', 'stopping'].includes(document.getElementById('send').dataset.mode), 10000);"
                         + CONTROL.replace("return {", "return {modes: window.__modes, "))
        # Usable again: with text in the box, the arrow, named Send.
        typed = page.js(TYPE.format(text="'Try it again.'") + CONTROL)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert "stop" in failed["modes"], failed
    # The box is empty once the message went: the shared composer's round button is Voice there.
    assert failed == {**failed, "mode": "voice", "name": "Voice", "disabled": False, "inert": None,
                      "stop": False}, failed
    assert typed == {**typed, "mode": "send", "name": "Send", "disabled": False, "inert": None,
                     "arrow": True, "stop": False}, typed


# In the dark (by the system's setting or chosen on the page) the control's border reaches
# 3:1 on the composer, as it does in the light; size, border width, radius, the breathing
# disc, the focus ring and the name match the light theme: only colours change.
@pytest.mark.parametrize("size", ["desktop"])
def test_in_the_dark_the_frame_s_border_stands_out_from_the_composer_and_nothing_else_changes(
        journey, tmp_path, size, monkeypatch):
    from tests.support.browser import Page

    planner = planner_standin.install(monkeypatch)
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        _signed_in(page, journey)
        page.js(TYPE.format(text="'Pagination drops the last partial page.'") + " return 1")
        idle_dark = (_media(page, prefers_color_scheme="dark"), page.js(FRAME))[1]
        _media(page, prefers_color_scheme="light")
        planner.holding.set()
        page.js("document.getElementById('input').focus(); return 1")
        page.press("Enter")
        _working(page)
        _hover(page, False)
        light = page.js(FRAME)
        _hover(page, True)
        light_hover = page.js(FRAME)
        _hover(page, False)
        _shot(page, f"stop-light-{size}-standin.png", "#composer .box")
        _shot(page, f"stop-light-control-{size}-standin.png", "#send")
        _media(page, prefers_color_scheme="dark")
        dark = page.js(FRAME)
        _shot(page, f"stop-dark-{size}-standin.png", "#composer .box")
        _shot(page, f"stop-dark-control-{size}-standin.png", "#send")
        _hover(page, True)
        dark_hover = page.js(FRAME)
        _hover(page, False)
        # The focus ring, from the keyboard, in each theme.
        ring = "document.getElementById('send').focus(); const s = getComputedStyle(document.getElementById('send'));" \
               " return [document.getElementById('send').matches(':focus-visible'), s.outlineStyle, s.outlineWidth, s.outlineOffset]"
        ring_dark = page.js(ring)
        # Dark chosen in Settings while the system is light.
        _media(page, prefers_color_scheme="light")
        ring_light = page.js(ring)
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        chosen = page.js(FRAME)
        page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")
        _media(page, prefers_color_scheme="dark")
        chosen_light = page.js(FRAME)
        page.js("document.documentElement.removeAttribute('data-theme'); return 1")
        # Reduced motion in the dark: still a still disc.
        _media(page, prefers_color_scheme="dark", prefers_reduced_motion="reduce")
        still = page.js(FRAME)
        _media(page, prefers_color_scheme="light", prefers_reduced_motion="no-preference")
        assert not page.errors, page.errors
    finally:
        planner.holding.clear()
        page.close()
    assert light["mode"] == dark["mode"] == chosen["mode"] == "stop", (light, dark, chosen)
    # In every theme, chosen by the system or on the page, hovered or not, the frame is one
    # colour on all four sides and reads on the composer (WCAG 1.4.11, 3:1). The colours are
    # the theme's own (a person chooses them in Appearance).
    for c in (light, light_hover, chosen_light, dark, dark_hover, chosen, idle_dark, still):
        assert len(set(c["border"])) == 1 and c["contrast"] >= 3, c
    # The same frame however the dark theme is chosen, and Send's frame is the same one.
    assert dark["border"] == chosen["border"] == idle_dark["border"] == still["border"], \
        (dark, chosen, idle_dark, still)
    assert light["border"] == chosen_light["border"], (light, chosen_light)
    # Nothing but colour changes with the theme (the fill is each theme's accent).
    same = lambda g: {k: v for k, v in g.items() if k != "fill"}
    for c, was in ((dark, light), (chosen, light), (dark_hover, light_hover)):
        assert same(c["geometry"]) == same(was["geometry"]), (c["geometry"], was["geometry"])
        assert c["pulse"] == was["pulse"] and c["name"] == was["name"] == "Stop generating", c
    w, h = light["geometry"]["size"]
    assert w == h >= 32 and light["geometry"]["widths"] == ["1px"] * 4, light
    assert light["pulse"][:3] == ["stop-breathe", "1.6s", "infinite"], light
    assert still["pulse"][0] == "none", still
    assert ring_dark == ring_light and ring_dark[:2] == [True, "solid"], (ring_dark, ring_light)
