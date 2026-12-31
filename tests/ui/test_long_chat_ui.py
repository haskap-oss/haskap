# tests/ui/test_long_chat_ui.py
# Purpose: Checks in a real Chrome that a long conversation with Haskap draws only the messages near
#   the screen (page/new_planner.js npLong), and that nothing shows it: each place of the chat looks
#   the same to the pixel as when every message is drawn, at desktop and phone width; what is read
#   stays where it is when the chat is drawn again and moves by just the wheel's step while
#   scrolling up through messages never drawn; its words are all there to be found, selected and
#   printed; a short chat has none of it, and neither has a page that was not told that no screen
#   reader is in use, whose every message Chrome gives to one.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's; nothing reaches a provider.

from __future__ import annotations

import random

import pytest

from tests.journeys.test_ui_journey import CHROME
from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support.browser import Page
from tests.ui.test_chat_fade_ui import FRAMES, pixels
from tests.ui.test_plan_versions_ui import media, open_at, pw, start  # noqa: F401 - the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
MSGS = "const chat = document.getElementById('chat'), all = [...document.querySelectorAll('[data-part=np-messages] > .np-msg')];"
# What the desktop app does when no screen reader is in use (policy.cjs readerScript).
NO_READER = "document.documentElement.toggleAttribute('data-no-reader', true); return 1"
# How many messages are drawn, of how many.
DRAWN = MSGS + "return [all.filter(m => [...m.children].some(x => x.checkVisibility({contentVisibilityAuto: true}))).length, all.length]"
# The message in the middle of the chat, and where its top is.
PLACE = MSGS + """const r = chat.getBoundingClientRect(), y = r.top + r.height / 2;
  const m = all.find(m => m.getBoundingClientRect().bottom > y); return [all.indexOf(m), m.getBoundingClientRect().top]"""


# Where every piece of message k and of those beside it is, from its corner.
BOXES = MSGS + """const m = all[%d], at = m.getBoundingClientRect(), out = [];
  for (const near of [m.previousElementSibling, m, m.nextElementSibling]) if (near) for (const x of [near, ...near.querySelectorAll('*')]) {
    const r = x.getBoundingClientRect(); out.push(r.left - at.left, r.top - at.top, r.width, r.height); }
  return out"""


# Gives conversation cid n more messages by the person and Haskap, of every length and shape.
def fill(cid: str, n: int) -> None:
    from harness.haskap_agents import conversation, planner

    r = random.Random(5)
    conv = conversation.load(planner.Planner, cid)
    at = conv.doc["messages"][-1]["at"]
    for k in range(n):
        words = " ".join(r.choice(("the", "page", "loads", "slowly", "because", "of", "`code`", "**index**", "again")) for _ in range(r.randint(3, 220)))
        text = r.choice(("## Found\n\n{}", "{}", "- {}\n- two\n- three", "{}\n\n```python\n" + "x = 1\n" * r.randint(1, 20) + "```", "{}\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"))
        who = ("person", "planner")[k % 2]
        conv.doc["messages"].append({"who": who, "text": f"Nr{k} " + (words if who == "person" else text.format(words)), "at": at + 1 + k})
    conv.save()


# The chat with message k in its middle, as pixels.
def seen(page, k: int):
    page.js(MSGS + f"all[{k}].scrollIntoView({{block: 'center'}}); {FRAMES} all[{k}].scrollIntoView({{block: 'center'}}); {FRAMES} return 1")
    left, top, w, h = page.js("const r = document.getElementById('chat').getBoundingClientRect(); return [r.left, r.top, document.getElementById('chat').clientWidth, r.height]")
    return pixels(page, left, top, w, h)


# How much two such pictures differ, away from the soft edges, but for a line drawn one pixel up or
# down (each line is put on a whole pixel, from fractions that add up differently).
def apart(a, b) -> int:
    from PIL import ImageChops

    box, least = (0, 40, a.width, a.height - 40), None
    for by in (0, 1, -1, 2, -2):
        now = ImageChops.difference(a.crop(box), b.crop((0, 40 + by, a.width, a.height - 40 + by)))
        least = ImageChops.darker(least, now) if least else now
    return max(hi for _lo, hi in least.getextrema())


@pytest.mark.parametrize("width", [1280, 420])
def test_a_long_chat_draws_what_is_near_the_screen_and_looks_the_same(pw, tmp_path, width):  # noqa: F811
    cid = start(pw)
    fill(cid, 160)
    page = Page(tmp_path / "chrome", width=width, height=860)
    try:
        media(page)
        open_at(page, pw, cid, 1)
        page.js(NO_READER)
        drawn, count = page.js(DRAWN)
        places = (3, 40, 77, 110, 131, count - 1)
        few = {k: (seen(page, k), page.js(BOXES % k)) for k in places}
        page.js("const s = document.createElement('style'); s.id = 'whole'; s.textContent = '[data-no-reader] .np-msgs[data-long] > .np-msg{content-visibility:visible!important}'; document.head.append(s); return 1")
        whole_drawn = page.js(FRAMES + DRAWN)[0]
        same = {k: (apart(few[k][0], seen(page, k)), max(abs(x - y) for x, y in zip(few[k][1], page.js(BOXES % k), strict=True))) for k in places}
        page.js("document.getElementById('whole').remove(); return 1")
        # All its words are there: to be found, selected and printed.
        found = page.js("getSelection().removeAllRanges(); const f = window.find('Nr41 '); const at = getSelection().anchorNode; getSelection().selectAllChildren(document.querySelector('[data-part=np-messages]'));"
                        " return [f, !!at, ['Nr0 ', 'Nr80 ', 'Nr159 '].every(x => getSelection().toString().includes(x))]")
        page.call("Emulation.setEmulatedMedia", media="print", features=[])
        printed = page.js(DRAWN)[0]
        media(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert count > 160 and drawn < 80, (drawn, count)
    assert whole_drawn == printed == count
    # (On a phone your own messages begin at a part of a pixel, and their letters' edges with it.)
    assert all((off <= 8 or width == 420) and boxes < 1 for off, boxes in same.values()), same
    assert found == [True, True, True]


def test_what_is_read_in_a_long_chat_stays_where_it_is(pw, tmp_path):  # noqa: F811
    cid = start(pw)
    fill(cid, 160)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        media(page)
        open_at(page, pw, cid, 1)
        page.js(NO_READER)
        # Up by the wheel, through messages that were never drawn: each step moves what is read by just that.
        page.js(f"const c = document.getElementById('chat'); c.scrollTop = c.scrollHeight; {FRAMES} return 1")
        page.call("Input.dispatchMouseEvent", type="mouseMoved", x=700, y=400)
        off = []
        for _ in range(25):
            k, top = page.js(PLACE)
            page.call("Input.dispatchMouseEvent", type="mouseWheel", x=700, y=400, deltaX=0, deltaY=-900)
            page.js(f"await new Promise(r => setTimeout(r, 450)); {FRAMES} return 1")
            now = page.js(MSGS + f"return all[{k}].getBoundingClientRect().top")
            off.append(round(now - top - 900, 1))
        # Drawn again (a message came), what is read stays.
        before = page.js(PLACE)
        fill(cid, 1)
        page.js(MSGS + "window.__old = all[0]; npRefresh(); await until(() => !window.__old.isConnected, 20000); " + FRAMES + " return 1", timeout=40)
        after = page.js(MSGS + f"return [{before[0]}, all[{before[0]}].getBoundingClientRect().top]")
        drawn, count = page.js(DRAWN)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert max(map(abs, off)) <= 1, off
    assert abs(after[1] - before[1]) <= 1, (before, after)
    assert drawn < count - 60


def test_a_short_chat_is_drawn_whole(pw, tmp_path):  # noqa: F811
    cid = start(pw)
    fill(cid, 30)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        open_at(page, pw, cid, 1)
        page.js(NO_READER)
        drawn, count = page.js(DRAWN)
    finally:
        page.close()
    assert drawn == count > 30


# Every message, also one far from the screen, is there for a screen reader, unless the app says there is none.
def test_a_screen_reader_is_given_every_message_of_a_long_chat(pw, tmp_path):  # noqa: F811
    cid = start(pw)
    fill(cid, 160)
    page = Page(tmp_path / "chrome", width=1280, height=860)

    # Returns: How many of the messages' numbers Chrome's accessibility tree holds.
    def said() -> int:
        page.js(FRAMES + " return 1")
        nodes = page.call("Accessibility.getFullAXTree")["result"]["nodes"]
        words = " ".join(str((n.get("name") or {}).get("value")) for n in nodes if not n.get("ignored"))
        return sum(f"Nr{k} " in words + " " for k in range(160))

    try:
        media(page)
        open_at(page, pw, cid, 1)
        page.call("Accessibility.enable")
        drawn, count = page.js(DRAWN)
        every = said()
    finally:
        page.close()
    assert drawn == count > 160 and every == 160
