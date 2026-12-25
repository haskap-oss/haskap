# tests/ui/test_chat_fade_ui.py
# Purpose: Checks the soft edges of a conversation with Haskap in a real Chrome (page/chat_fade.js):
#   none at the top when it is at the very top nor at the bottom when it is at the very bottom, each
#   eased in over the first pixels of scrolling, a mask on the scroller with nothing painted over a
#   background picture; the bottom one never flickers while a chat that follows its bottom grows, and
#   is right as the message box, the questions panel, the plan's cards, the window and the panel
#   beside the chat change the room there is; no scroll position is changed; clicks pass, a focus
#   ring near an edge is whole; the scrollbar, a full-screen graph, a graph's details sheet on a phone and the
#   panel beside the chat are whole; none on other pages, in print, forced colours and higher
#   contrast; a long chat with graphs scrolls as smoothly with it as without; desktop and phone
#   width, light, dark and a theme of the person's own with a picture and Match text to the
#   background on.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Haskap's turns are the stand-in planner's; nothing reaches a provider. HASKAP_TEST_SHOTS names a
# directory for screenshots (its "chat-fade" folder).

from __future__ import annotations

import base64
import io
import itertools

import pytest

from tests.journeys.test_ui_journey import CHROME
from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support import planner_standin
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_plan_versions_ui import (  # noqa: F401 - the fixture
    LONG,
    OWN,
    media,
    open_at,
    pw,
    start,
    task,
)

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]
SHOTS = shots_folder("chat-fade")
FRAMES = "await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r, 60))));"
STATE = """const c = document.getElementById('chat'), s = getComputedStyle(c);
  return {fade: 'fade' in c.dataset, mask: s.maskImage !== 'none', f: Number(s.getPropertyValue('--cf') || 0), b: Number(s.getPropertyValue('--cf-b') || 0), top: c.scrollTop, rest: c.scrollHeight - c.clientHeight - c.scrollTop, high: c.clientHeight,
    left: c.getBoundingClientRect().left, edge: c.getBoundingClientRect().top, w: c.clientWidth, sw: document.documentElement.scrollWidth, iw: innerWidth}"""
# A picture behind the page, bright stripes over a dark ground (Match text on).
PICTURE = """const c = document.createElement('canvas'); c.width = 1600; c.height = 1000; const x = c.getContext('2d');
  x.fillStyle = '#14233A'; x.fillRect(0, 0, 1600, 1000); x.fillStyle = '#2F6C8C'; for (let i = 0; i < 1600; i += 80) x.fillRect(i, 0, 40, 1000);
  const b = await new Promise(r => c.toBlob(r, 'image/png')); await HaskapBackdrop.images.put('img-test', b);
  HaskapBackdrop.apply({effect: 'image', image: 'img-test', dim: 0, match: true});
  await until(() => HaskapBackdrop.state().renderer === 'image' || document.querySelector('.haskap-backdrop').dataset.renderer === 'image', 10000);
  await new Promise(r => setTimeout(r, 2500)); return (HaskapBackdrop.state().tones || {}).chat || ''"""


# Scrolls the chat to y.
def scroll(page, y: int) -> None:
    page.js(f"document.getElementById('chat').scrollTop = {y}; {FRAMES} return 1")


# The pixels of the page's box (x, y, w, h), as PIL's RGB image.
def pixels(page, x, y, w, h):
    from PIL import Image

    data = page.call("Page.captureScreenshot", clip={"x": x, "y": y, "width": w, "height": h, "scale": 1})
    return Image.open(io.BytesIO(base64.b64decode(data["result"]["data"]))).convert("RGB")


# The same box drawn without the mask.
def plain(page, *box):
    page.js(f"document.getElementById('chat').style.setProperty('mask-image', 'none', 'important'); {FRAMES} return 1")
    try:
        return pixels(page, *box)
    finally:
        page.js(f"document.getElementById('chat').style.removeProperty('mask-image'); {FRAMES} return 1")


# The largest difference of a channel between rows top to bottom of two images.
def differ(a, b, top: int, bottom: int) -> int:
    from PIL import ImageChops

    box = (0, top, a.width, bottom)
    return max(hi for _lo, hi in ImageChops.difference(a.crop(box), b.crop(box)).getextrema())


def shot(page, name: str) -> None:
    if SHOTS.name:
        page.js(FRAMES + " return 1")
        page.shot(SHOTS / name)


# A conversation with a plan and two long replies. Returns: its id.
def long_one(w, n: int = 2) -> str:
    from harness.haskap_agents import planner

    cid = start(w)
    for k in range(n):
        w["standin"].queue.append([("text", f"Part {k}.\n\n" + LONG * 2)])
        planner.say(cid, f"Tell me more {k}")
    return cid


def test_the_top_edge_fades_once_scrolled_and_only_then(pw, tmp_path):  # noqa: F811
    cid = long_one(pw)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        media(page)
        open_at(page, pw, cid, 1)
        at = {}
        for y in (0, 6, 12, 24, 400, 1400, 0):
            scroll(page, y)
            at[y] = page.js(STATE)
        scroll(page, 0)
        s = page.js(STATE)
        box = (s["left"], s["edge"], s["w"], 120)
        same = differ(pixels(page, *box), plain(page, *box), 0, 120)
        # In a long reply: the top rows fade to the page behind, the rest is as it was.
        scroll(page, 1500)
        faded, whole = pixels(page, *box), plain(page, *box)
        top, below = differ(faded, whole, 0, 12), differ(faded, whole, 26, 120)
        # A click in the fading rows reaches what is there, and its words can be selected.
        hit = page.js("""const r = document.getElementById('chat').getBoundingClientRect(), e = document.elementFromPoint(r.left + r.width / 2, r.top + 6);
            const m = e.closest('[data-part=np-messages]'); getSelection().selectAllChildren(m || e); return [!!m, getSelection().toString().length > 100]""")
        # The scrollbar stays whole.
        bar = (s["left"] + s["w"], s["edge"], 1280 - s["left"] - s["w"] - 20, 60)
        rail = differ(pixels(page, *bar), plain(page, *bar), 0, 60)
        # Print, forced colours and higher contrast: none.
        off = {}
        for name, feats, kind in (("print", [], "print"), ("forced", [{"name": "forced-colors", "value": "active"}], ""),
                                  ("contrast", [{"name": "prefers-contrast", "value": "more"}], "")):
            page.call("Emulation.setEmulatedMedia", media=kind, features=feats)
            off[name] = page.js(STATE)["mask"]
        page.call("Emulation.setEmulatedMedia", media="", features=[])
        media(page)
        on = page.js(FRAMES + STATE)["mask"]
        # Other pages: none, and none of it left; back, it comes again.
        away = []
        for where in ("#settings", "#catalog", "#help", ""):
            page.js(f"location.hash = '{where}'; await new Promise(r => setTimeout(r, 400)); const c = document.getElementById('chat'); c.scrollTop = 300; {FRAMES} return 1")
            away.append(page.js("const c = document.getElementById('chat'); return ['fade' in c.dataset, getComputedStyle(c).maskImage, c.style.getPropertyValue('--cf')]"))
        page.js(f"location.hash = '#planner/{cid}'; await until(() => document.querySelector('#plan-card .g-host svg'), 30000); await new Promise(r => setTimeout(r, 600)); return 1")
        scroll(page, 300)
        back = page.js(STATE)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert at[0]["f"] == 0 and at[0]["b"] == 1 and same <= 2, (at, same)
    assert 0.2 <= at[6]["f"] <= 0.3 and 0.45 <= at[12]["f"] <= 0.55 and at[24]["f"] == 1 == at[1400]["f"], at
    assert at[6]["mask"] and at[400]["mask"], at
    assert top > 10 and below <= 2 and rail <= 2, (top, below, rail)
    assert hit == [True, True], hit
    assert off == {"print": False, "forced": False, "contrast": False} and on, (off, on)
    assert away == [[False, "none", ""]] * 4 and back["fade"] and back["mask"], (away, back)


# A focus ring near the edge is whole, a full-screen graph is not masked, the panel beside the chat and
# a menu are outside it.
def test_the_focus_ring_full_screen_and_panels_are_whole(pw, tmp_path):  # noqa: F811
    cid = long_one(pw)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    try:
        media(page)
        open_at(page, pw, cid, 1)
        page.js("const c = document.getElementById('chat'), b = document.querySelector('#plan-card [data-part=plan-fold]');"
                " c.scrollTop += b.getBoundingClientRect().top - c.getBoundingClientRect().top - 4; " + FRAMES + " return 1")
        s = page.js(STATE)
        box = (s["left"], s["edge"], s["w"], 60)
        without = differ(pixels(page, *box), plain(page, *box), 0, 24)
        page.press("Tab")
        page.js("document.querySelector('#plan-card [data-part=plan-fold]').focus({preventScroll: true}); " + FRAMES + " return 1")
        ring = page.js("return document.activeElement.matches(':focus-visible')")
        with_ring = differ(pixels(page, *box), plain(page, *box), 0, 60)
        page.js("document.activeElement.blur(); document.querySelector('#plan-card .g-host').scrollIntoView({block: 'start'}); " + FRAMES + " return 1")
        scrolled = page.js(STATE)
        page.js("[...document.querySelectorAll('#plan-card .g-host button')].find(b => b.textContent === 'Full screen').click(); " + FRAMES + " return 1")
        full = page.js(STATE)
        over = page.js("return !!document.elementFromPoint(640, 840).closest('.g-full') && !!document.elementFromPoint(1200, 42).closest('.g-full')")
        shot(page, "full-screen-graph.png")
        page.press("Escape")
        page.js(FRAMES + " return 1")
        after = page.js(STATE)
        page.js("document.querySelector('[data-part=ws-open]').click(); " + FRAMES + " return 1")
        side = page.js("return !document.getElementById('chat').contains(document.querySelector('[data-part=ws-side]'))")
        page.js("wsClose(); return 1")
        # On a phone a graph's details are a sheet fixed to the window: not masked away.
        page.size(390, 844)
        page.js("await new Promise(r => setTimeout(r, 500)); document.querySelector('#plan-card .g-host').scrollIntoView({block: 'start'}); " + FRAMES + " return 1")
        phone = page.js(STATE)
        page.js("document.querySelector('#plan-card .g-panel').hidden = false; " + FRAMES + " return 1")
        sheet = page.js(STATE)
        low = page.js("const r = document.querySelector('#plan-card .g-panel').getBoundingClientRect(); return [r.bottom, innerHeight, !!document.elementFromPoint(195, innerHeight - 12).closest('.g-panel')]")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert without > 8 and ring and with_ring <= 2, (without, ring, with_ring)
    assert scrolled["mask"] and not full["mask"] and over and after["mask"], (scrolled, full, over, after)
    assert side and phone["mask"] and not sheet["mask"] and low[2], (phone, sheet, low)


# In a theme of the person's own with a picture behind the page (Match text to the background on), at
# both widths: the picture shows through where the words fade, nothing is painted in the page's colour.
@pytest.mark.parametrize("width,height", [(1280, 860), (390, 844)])
def test_it_fades_into_whatever_is_behind(pw, tmp_path, width, height):  # noqa: F811
    cid = long_one(pw)
    name = "desktop" if width > 500 else "phone"
    page = Page(tmp_path / "chrome", width=width, height=height)
    got = {}
    try:
        media(page)
        open_at(page, pw, cid, 1)
        for look in ("light", "dark", "own"):
            media(page, "dark" if look == "dark" else "light")
            if look == "own":
                assert page.js(OWN) == "st-own12345"
                tone = page.js(PICTURE, timeout=60)
            scroll(page, 0)
            shot(page, f"top-{name}-{look}.png")
            scroll(page, 1500)
            s = page.js(STATE)
            # The first row is as if the chat were not there.
            box = (s["left"], s["edge"], s["w"], 40)
            here = pixels(page, *box)
            page.js(f"document.getElementById('thread').style.visibility = 'hidden'; {FRAMES} return 1")
            bare = pixels(page, *box)
            page.js(f"document.getElementById('thread').style.visibility = ''; {FRAMES} return 1")
            got[look] = (s, differ(here, bare, 0, 1), differ(here, bare, 26, 40))
            shot(page, f"scrolled-{name}-{look}.png")
        assert not page.errors, page.errors
    finally:
        page.close()
    for look, (s, first, low) in got.items():
        assert s["f"] == 1 and s["sw"] <= s["iw"] + 1, (look, s)
        assert first <= 14 and low > 20, (look, first, low)
    assert tone in ("light", "dark"), tone


# A long chat with three graphs scrolls as smoothly with the fade as without it.
def test_scrolling_a_long_chat_with_graphs_costs_nothing_to_see(pw, tmp_path):  # noqa: F811
    from harness.haskap_agents import planner

    cid = long_one(pw, 3)
    for n in (2, 3):
        pw["standin"].queue.append([("call", "propose_task", task(n)), ("text", "Done. " + LONG * 2)])
        planner.say(cid, "Change it")
    page = Page(tmp_path / "chrome", width=1280, height=860)
    run = """const c = document.getElementById('chat'), gaps = []; c.scrollTop = 0; await new Promise(r => setTimeout(r, 200)); let last = performance.now(), y = 0;
      await new Promise(done => { const step = t => { gaps.push(t - last); last = t; y += 12; c.scrollTop = y; if (gaps.length < 150) requestAnimationFrame(step); else done(); }; requestAnimationFrame(step); });
      gaps.shift(); gaps.sort((a, b) => a - b); return {median: gaps[gaps.length >> 1], p95: gaps[Math.floor(gaps.length * .95)]}"""
    try:
        media(page)
        open_at(page, pw, cid, 3)
        page.js("for (const b of document.querySelectorAll('.plan-card[data-collapsed] [data-part=plan-fold]')) b.click();"
                " await until(() => document.querySelectorAll('.plan-card .g-host svg').length >= 3, 30000); await new Promise(r => setTimeout(r, 1500)); return 1")
        rounds = []
        for _ in range(3):
            page.js("document.getElementById('chat').style.removeProperty('mask-image'); return 1")
            with_it = page.js(run, timeout=60)
            page.js("document.getElementById('chat').style.setProperty('mask-image', 'none', 'important'); return 1")
            rounds.append((with_it, page.js(run, timeout=60)))
        assert not page.errors, page.errors
    finally:
        page.close()
    print("frame gaps with and without:", rounds)
    best_with = min(a["p95"] for a, _ in rounds)
    best_without = min(b["p95"] for _, b in rounds)
    assert best_with <= best_without + 9, rounds


# What the bottom edge should show for the distance to the bottom.
def low(s: dict) -> float:
    return max(0.0, min(1.0, (s["rest"] - 1) / 24))


# Waits until the bottom edge shows what the distance says. Returns: the state.
def settled(page) -> dict:
    page.js("await new Promise(r => setTimeout(r, 900)); return 1")
    s = page.js(STATE)
    assert abs((s["b"] if s["fade"] else 0) - low(s)) <= 0.02, s
    return s


def end(page, back: int = 0) -> None:
    page.js(f"const c = document.getElementById('chat'); c.scrollTop = c.scrollHeight - c.clientHeight - {back}; {FRAMES} return 1")


# The mirror of the top: both in the middle, none at the very bottom (Start run and the newest reply
# are whole there), eased over the last pixels; none at either end of a chat that fits.
def test_the_bottom_edge_is_the_top_ones_mirror(pw, tmp_path):  # noqa: F811
    from harness.haskap_agents import planner

    cid = long_one(pw)
    pw["standin"].queue.append([("call", "propose_task", task(2)), ("text", "Done.")])
    planner.say(cid, "Change it")
    short = planner.start("Hello", planner_standin.CONNECTION)["id"]
    page = Page(tmp_path / "chrome", width=1280, height=860)
    at, near = {}, {}
    try:
        media(page)
        open_at(page, pw, cid, 2)
        for back in (0, 7, 13, 25, 400):
            end(page, back)
            at[back] = page.js(STATE)
        end(page)
        s = page.js(STATE)
        box = (s["left"], s["edge"] + s["high"] - 120, s["w"], 120)
        # At the very bottom nothing is dimmed: Start run, the last words.
        whole = differ(pixels(page, *box), plain(page, *box), 0, 120)
        start_in = page.js("const r = document.getElementById('plan-start').getBoundingClientRect(), c = document.getElementById('chat').getBoundingClientRect(); return r.bottom <= c.bottom && r.bottom > c.bottom - 160")
        # In the middle of a long reply: both.
        scroll(page, 1500)
        mid = page.js(STATE)
        lower = differ(pixels(page, *box), plain(page, *box), 108, 120)
        above = differ(pixels(page, *box), plain(page, *box), 0, 94)
        hit = page.js("const r = document.getElementById('chat').getBoundingClientRect(); return !!document.elementFromPoint(r.left + r.width / 2, r.bottom - 5).closest('[data-part=np-messages]')")
        bar = (s["left"] + s["w"], s["edge"] + s["high"] - 60, 1280 - s["left"] - s["w"] - 20, 60)
        rail = differ(pixels(page, *bar), plain(page, *bar), 0, 60)
        # A focus ring near the bottom edge is whole.
        page.js("document.querySelector('#plan-card [data-part=plan-fold]').focus({preventScroll: true}); return 1")
        page.press("Tab")
        page.js("const c = document.getElementById('chat'), b = document.querySelector('#plan-card [data-part=plan-fold]'); b.focus({preventScroll: true});"
                " c.scrollTop += b.getBoundingClientRect().bottom - c.getBoundingClientRect().bottom + 6; " + FRAMES + " return 1")
        ring = page.js("return document.activeElement.matches(':focus-visible')")
        near["ring"] = differ(pixels(page, *box), plain(page, *box), 70, 120)
        page.js("document.activeElement.blur(); " + FRAMES + " return 1")
        near["none"] = differ(pixels(page, *box), plain(page, *box), 70, 120)
        off = {}
        for name, feats, kind in (("print", [], "print"), ("forced", [{"name": "forced-colors", "value": "active"}], "")):
            page.call("Emulation.setEmulatedMedia", media=kind, features=feats)
            off[name] = page.js(STATE)["mask"]
        page.call("Emulation.setEmulatedMedia", media="", features=[])
        media(page)
        page.js(f"location.hash = '#planner/{short}'; await until(() => view.id === '{short}' && document.querySelector('.np-msg[data-who=planner]'), 10000); return 1")
        fits = settled(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert at[0]["b"] == 0 or not at[0]["fade"], at
    assert at[0]["f"] == 1 and 0.2 <= at[7]["b"] <= 0.3 and 0.45 <= at[13]["b"] <= 0.55 and at[25]["b"] == 1 == at[400]["b"], at
    assert whole <= 2 and start_in and mid["f"] == 1 == mid["b"], (whole, start_in, mid)
    assert lower > 10 and above <= 2 and rail <= 2 and hit, (lower, above, rail, hit)
    assert ring and near["ring"] <= 2 and near["none"] > 8, (ring, near)
    assert not any(off.values()) and not fits["fade"] and not fits["mask"] and fits["rest"] == 0, (off, fits)


# The bottom edge of every frame for ms, while js runs: [--cf-b or 0].
EDGES = """const c = document.getElementById('chat'), out = []; let going = true; const t0 = performance.now();
  (async () => { %s })().then(() => { going = false; });
  await new Promise(done => { const step = () => { out.push('fade' in c.dataset ? Number(c.style.getPropertyValue('--cf-b') || 0) : 0); if ((going && performance.now() - t0 < 8000) || performance.now() - t0 < 300) requestAnimationFrame(step); else done(); }; requestAnimationFrame(step); });
  return out"""


# A chat that follows its bottom while it grows never shows the edge, whether the follow comes the same
# frame or a few later; one that stays behind shows it after a moment, step by step.
def test_a_growing_chat_never_flickers(pw, tmp_path):  # noqa: F811
    cid = long_one(pw)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    grow = "{ const d = document.createElement('div'); d.style.height = '34px'; document.querySelector('[data-part=np-messages]').append(d); }"
    try:
        media(page)
        open_at(page, pw, cid, 1)
        end(page)
        settled(page)
        follow = page.js(EDGES % f"for (let i = 0; i < 30; i++) {{ {grow} c.scrollTop = c.scrollHeight; await new Promise(r => setTimeout(r, 40)); }}", timeout=60)
        late = page.js(EDGES % f"for (let i = 0; i < 20; i++) {{ {grow} await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); c.scrollTop = c.scrollHeight; await new Promise(r => setTimeout(r, 60)); }}", timeout=60)
        before = page.js(STATE)
        behind = page.js(EDGES % f"{grow} {grow} {grow} await new Promise(r => setTimeout(r, 900));", timeout=60)
        after = page.js(STATE)
        # A real turn under way: what Haskap does grows the chat; its scroll is not touched.
        end(page)
        pw["standin"].queue.append([*(("call", "workspace_write", {"path": f"n{k}.md", "text": "x"}) for k in range(3)), ("wait", "go"),
                                    ("call", "workspace_write", {"path": "last.md", "text": "x"}), ("wait", "stop"), ("text", "Done.")])
        page.js(f"await post('/api/agents/c/{cid}/say', {{text: 'Write notes'}}); npRefresh(); await until(() => document.querySelector('[data-part=np-agent-working]'), 20000); return 1")
        streaming = settled(page)
        shot(page, "streaming-desktop-light.png")
        end(page)
        live_end = settled(page)
        shot(page, "streaming-bottom-desktop-light.png")
        pw["standin"].gate("go").set()
        page.js("await until(() => document.body.innerText.includes('last.md'), 20000); return 1")
        settled(page)
        pw["standin"].gate("stop").set()
        page.js(f"await until(async () => !(await api('/api/agents/c/{cid}')).speaking, 20000); await new Promise(r => setTimeout(r, 2500)); return 1")
        settled(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert max(follow) == 0 and max(late) == 0, (follow, late)
    assert before["top"] == after["top"] and after["b"] == 1 and after["rest"] > 60, (before, after)
    jumps = [b - a for a, b in itertools.pairwise(behind)]
    assert behind[:5] == [0] * 5 and max(behind) == 1 and max(jumps) <= 0.31 and min(jumps) >= 0, behind
    assert streaming["fade"] and live_end["rest"] <= 1, (streaming, live_end)


# The room changes: the message box growing, the questions panel, cards folding, a version coming, the
# window, the panel beside the chat, a phone's keyboard. Each time the edge is what the distance says,
# and the chat stays scrolled where it was.
def test_it_is_right_as_the_room_changes(pw, tmp_path):  # noqa: F811
    survey = {"questions": [{"question": "Which language should it be written in?", "sets": "other",
                             "options": [{"label": x, "detail": "one way"} for x in ("Python", "Go", "Rust")]}]}
    cid = long_one(pw)
    page = Page(tmp_path / "chrome", width=1280, height=860)
    tops: dict = {}
    try:
        media(page)
        open_at(page, pw, cid, 1)
        end(page)
        # A long text in the box takes the chat's room: its end is cut there until it is scrolled to.
        a = settled(page)
        page.js("const i = document.getElementById('input'); i.value = 'line\\n'.repeat(8); i.dispatchEvent(new Event('input', {bubbles: true})); return 1")
        tall = settled(page)
        tops["box"] = (a["top"], tall["top"])
        end(page)
        tall_end = settled(page)
        page.js("const i = document.getElementById('input'); i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true})); return 1")
        settled(page)
        # Folding and opening a card, in the middle.
        page.js("document.getElementById('plan-card').scrollIntoView({block: 'start'}); return 1")
        for _ in range(2):
            b = page.js(STATE)
            page.click("#plan-card [data-part=plan-fold]")
            c = settled(page)
            tops.setdefault("fold", []).append((b["top"], c["top"], c["rest"]))
        # A version coming live, the chat at its bottom.
        end(page)
        pw["standin"].queue.append([("call", "propose_task", task(2)), ("text", "Done.")])
        page.js(f"await post('/api/agents/c/{cid}/say', {{text: 'Change it'}}); npRefresh(); await until(() => document.querySelector('#plan-card[data-version=\"2\"] #plan-start'), 30000); await new Promise(r => setTimeout(r, 2500)); return 1")
        settled(page)
        # The questions panel above the box.
        end(page)
        pw["standin"].queue.append([("call", "ask_questions", survey), ("text", "A few questions.")])
        page.js(f"await post('/api/agents/c/{cid}/say', {{text: 'Ask me'}}); npRefresh(); await until(() => document.querySelector('[data-part=np-survey]'), 30000); return 1")
        asked = settled(page)
        shot(page, "questions-panel-desktop-light.png")
        end(page)
        asked_end = settled(page)
        # The window, a phone and its keyboard, and the panel beside the chat.
        for w, h in ((1280, 620), (900, 860), (390, 844), (390, 420), (1280, 860)):
            page.size(w, h)
            settled(page)
            end(page)
            assert settled(page)["rest"] <= 1
        scroll(page, 900)
        page.js("document.querySelector('[data-part=ws-open]').click(); return 1")
        settled(page)
        page.js("wsClose(); return 1")
        settled(page)
        assert not page.errors, page.errors
    finally:
        page.close()
    assert tops["box"][0] == tops["box"][1] and tall["rest"] > 20 and tall["b"] > 0.8, (tops, tall)
    assert tall_end["rest"] <= 1 and not tall_end["b"], tall_end
    assert asked["fade"] and asked_end["rest"] <= 1, (asked, asked_end)
    assert all(t[0] == t[1] for t in tops["fold"]) or all(t[2] >= 0 for t in tops["fold"]), tops


# Both edges and the bottom, at both widths and in each look.
@pytest.mark.parametrize("width,height", [(1280, 860), (390, 844)])
def test_both_edges_in_each_look(pw, tmp_path, width, height):  # noqa: F811
    cid = long_one(pw)
    name = "desktop" if width > 500 else "phone"
    page = Page(tmp_path / "chrome", width=width, height=height)
    got = {}
    try:
        media(page)
        open_at(page, pw, cid, 1)
        for look in ("light", "dark", "own"):
            media(page, "dark" if look == "dark" else "light")
            if look == "own":
                assert page.js(OWN) == "st-own12345"
                page.js(PICTURE, timeout=60)
            scroll(page, 1500)
            page.js("await new Promise(r => setTimeout(r, 700)); return 1")
            s = page.js(STATE)
            box = (s["left"], s["edge"] + s["high"] - 40, s["w"], 40)
            here = pixels(page, *box)
            page.js(f"document.getElementById('thread').style.visibility = 'hidden'; {FRAMES} return 1")
            bare = pixels(page, *box)
            page.js(f"document.getElementById('thread').style.visibility = ''; {FRAMES} return 1")
            got[look] = (s, differ(here, bare, 39, 40), differ(here, bare, 0, 14))
            shot(page, f"both-{name}-{look}.png")
            end(page)
            page.js("await new Promise(r => setTimeout(r, 500)); return 1")
            shot(page, f"bottom-{name}-{look}.png")
            last = page.js(STATE)
            assert not last["b"] and last["rest"] <= 1, last
        assert not page.errors, page.errors
    finally:
        page.close()
    for look, (s, edge, inside) in got.items():
        assert s["f"] == 1 == s["b"] and edge <= 14 and inside > 20, (look, s, edge, inside)
