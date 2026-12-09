# tests/ui/test_page_rtl_ui.py
# Purpose: Checks in headless Chrome that the served page reads right to left for a Hebrew or Arabic
#   page and left to right for an English one: the server sets <html dir="rtl"> (harness.ui.words
#   .localise); the sidebar is on the right edge (on the left in English), on a phone its drawer
#   too; the composer's send button is at its inline end and Attach at its start; code, a code
#   block and a file path stay left to right; a closed chevron points toward the inline end; the
#   notifications panel and the approval mode's pop-up open lined up with their control's inline
#   start or end and wholly inside the window; a workflow graph's drawing stays left to right, each
#   step's words inside its card, while its details panel opens at the inline end, the chosen step
#   brought clear of it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The page is served by the real server with a small Hebrew catalogue of its own (a temporary
# folder stands in for harness/ui/words) and the language in force set to Hebrew or English.
# HASKAP_TEST_SHOTS names a directory for screenshots (its "page-rtl" folder).

from __future__ import annotations

import json

import pytest

from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder
from tests.ui.test_brand import served  # noqa: F401 - the fixture

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("page-rtl")
FRAMES = "await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r, 120))));"
# A few of the page's words in Hebrew: enough for the server to call the page translated.
HEBREW = {"Catalog": "קטלוג", "Library": "ספרייה", "New conversation": "שיחה חדשה", "Search": "חיפוש"}


# The page served in `code` (he: right to left, through a catalogue of its own; en: as written),
# open at `path` in a new Chrome of `width` x `height`, its sidebar drawn. Returns: the Page.
def _open(served, monkeypatch, tmp_path, code: str, path: str = "/", width: int = 1280,  # noqa: F811
          height: int = 860) -> Page:
    from harness.runtime import language
    from harness.ui import words

    folder = tmp_path / "words"
    folder.mkdir(exist_ok=True)
    (folder / "he.json").write_text(json.dumps(HEBREW, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(words, "WORDS", folder)
    monkeypatch.setattr(words, "_CACHE", {})
    monkeypatch.setattr(language, "current", lambda: code)
    page = Page(tmp_path / f"chrome-{code}-{width}", width=width, height=height)
    signin.open_signed_in(page, served, path, session=served["session"])
    page.js("await until(() => document.querySelector('.side') && document.querySelector('#send')"
            " && document.fonts.status === 'loaded', 30000);" + FRAMES + " return 1")
    return page


def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js(FRAMES + " return 1")
        page.shot(SHOTS / f"{name}.png")


# Where the page's frame and composer are, and how code and a chevron are drawn there.
LAYOUT = """
  const r = s => { const e = document.querySelector(s); if (!e) return null;
    const b = e.getBoundingClientRect(); return {l: b.left, r: b.right, t: b.top, b: b.bottom, w: b.width}; };
  // A message with code in it, a code block, a file path and a closed fold, as the chat draws them.
  const md = document.createElement('div'); md.className = 'md'; md.id = 'rtl-md';
  md.innerHTML = '<p>שלום <code id="rtl-code">git push -u origin main</code> כאן.</p>'
    + '<pre id="rtl-pre">ls -la src/</pre><div class="crumb" id="rtl-path">/home/me/project</div>'
    + '<details id="rtl-fold"><summary>פרטים</summary><p>x</p></details>';
  document.getElementById('thread').prepend(md);
  await new Promise(r => requestAnimationFrame(r));
  const pre = document.getElementById('rtl-pre'), range = document.createRange();
  range.selectNodeContents(pre); const text = range.getBoundingClientRect(), box = pre.getBoundingClientRect();
  const before = getComputedStyle(document.querySelector('#rtl-fold > summary'), '::before');
  const out = {dir: document.documentElement.dir, lang: document.documentElement.lang, w: innerWidth,
    side: r('.side'), box: r('.composer .box'), send: r('#send'), attach: r('#attach'),
    code: getComputedStyle(document.getElementById('rtl-code')).direction,
    pre: getComputedStyle(pre).direction, preText: [text.left - box.left, box.right - text.right],
    path: getComputedStyle(document.getElementById('rtl-path')).direction,
    chevron: before.scale};
  md.remove();
  return out;"""


@pytest.mark.parametrize("code", ["he", "en"])
def test_the_frame_composer_and_code_read_the_pages_way(served, monkeypatch, tmp_path, code):  # noqa: F811
    rtl = code == "he"
    page = _open(served, monkeypatch, tmp_path, code)
    try:
        v = page.js(LAYOUT)
        _shot(page, f"home-{code}")
    finally:
        page.close()
        page.quit()
    assert v["dir"] == ("rtl" if rtl else "") and v["lang"] == code, v
    side, box, send, attach, w = v["side"], v["box"], v["send"], v["attach"], v["w"]
    if rtl:
        # The sidebar on the right edge; the composer's send button at its left end, Attach at its right.
        assert side["r"] > w - 40 and side["l"] > w / 2, v
        assert send["r"] < box["l"] + box["w"] / 2 < attach["l"], v
        assert v["chevron"] == "-1 1", v
    else:
        assert side["l"] < 40 and side["r"] < w / 2, v
        assert attach["r"] < box["l"] + box["w"] / 2 < send["l"], v
        assert v["chevron"] in ("none", ""), v
    # Code, a code block and a path run left to right either way: the block's text starts at its left.
    assert v["code"] == v["pre"] == v["path"] == "ltr", v
    assert v["preText"][0] < 40 < v["preText"][1], v


# The notifications panel and the approval mode's pop-up: their place against their control.
MENUS = """
  const r = e => { const b = e.getBoundingClientRect(); return {l: b.left, r: b.right, t: b.top, b: b.bottom}; };
  const out = {w: innerWidth, h: innerHeight};
  document.getElementById('notif-bell').click();
  const panel = await until(() => { const p = document.querySelector('.notif-panel');
    return p && p.getBoundingClientRect().width ? p : null; });
  await new Promise(res => setTimeout(res, 250));
  out.bell = r(document.getElementById('notif-bell')); out.panel = r(panel);
  document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
  document.getElementById('notif-bell').click();
  await new Promise(res => setTimeout(res, 250));
  const chip = document.querySelector('.box-bar .cmp-approval');
  if (chip && chip.getBoundingClientRect().width) {
    chip.click();
    const menu = await until(() => document.querySelector('[data-part=composer-approval-menu][data-ready=true]'));
    await new Promise(res => setTimeout(res, 250));
    out.chip = r(chip); out.approval = r(menu);
  }
  return out;"""


@pytest.mark.parametrize("code", ["he", "en"])
def test_pop_ups_open_from_their_controls_side_inside_the_window(served, monkeypatch, tmp_path, code):  # noqa: F811
    rtl = code == "he"
    page = _open(served, monkeypatch, tmp_path, code)
    try:
        v = page.js(MENUS)
        _shot(page, f"approval-{code}")
    finally:
        page.close()
        page.quit()
    for name in ("panel", "approval"):
        if name not in v:
            continue
        m = v[name]
        assert m["l"] >= 0 and m["r"] <= v["w"] and m["t"] >= 0 and m["b"] <= v["h"], (name, v)
    # The panel's inline start on the bell's: its right edge on the bell's right edge right to left.
    bell, panel = v["bell"], v["panel"]
    if rtl:
        assert abs(panel["r"] - bell["r"]) <= 2, v
    else:
        assert abs(panel["l"] - bell["l"]) <= 2, v
    if "approval" in v:
        # Its inline end on the chip's: the chip's left edge right to left, its right edge left to right.
        chip, menu = v["chip"], v["approval"]
        assert abs((menu["l"] - chip["l"]) if rtl else (menu["r"] - chip["r"])) <= 2, v


def test_a_phone_drawer_opens_from_the_right_edge(served, monkeypatch, tmp_path):  # noqa: F811
    page = _open(served, monkeypatch, tmp_path, "he", width=390, height=844)
    try:
        page.click("#menu")
        v = page.js("await until(() => document.body.classList.contains('nav-open'));" + FRAMES
                    + " const b = document.querySelector('.side').getBoundingClientRect();"
                    " const x = document.querySelector('.side .close-nav').getBoundingClientRect();"
                    " const t = document.createRange(); t.selectNodeContents(document.querySelector('.side .brand'));"
                    " const m = t.getBoundingClientRect();"
                    " return {w: innerWidth, l: b.left, r: b.right, x: [x.left, x.right], brand: [m.left, m.right]}")
        _shot(page, "phone-drawer-he")
    finally:
        page.close()
        page.quit()
    assert v["r"] > v["w"] - 20 and v["l"] > 20, v
    # Its close button at the drawer's inline end (left), clear of the logo and name at its start.
    assert v["x"][1] <= v["brand"][0], v
    assert v["x"][0] < v["l"] + 80, v


# A catalog entry's graph: the drawing's direction, each card's words inside it, the panel's side.
GRAPH = """
  const svg = await until(() => document.querySelector('.g-canvas svg .g-node') && document.querySelector('.g-canvas svg'), 30000);
  await new Promise(res => setTimeout(res, 600));
  const nodes = [...svg.querySelectorAll('.g-node')].filter(n => n.querySelector('.g-card') && n.querySelector('.g-title'));
  const outside = nodes.filter(n => { const c = n.querySelector('.g-card').getBoundingClientRect(),
    t = n.querySelector('.g-title').getBoundingClientRect();
    return t.width && (t.left < c.left - 1 || t.right > c.right + 1); }).map(n => n.querySelector('.g-title').textContent);
  const canvas = svg.closest('.g-canvas').getBoundingClientRect();
  nodes[0].dispatchEvent(new MouseEvent('click', {bubbles: true}));
  const panel = await until(() => { const p = svg.closest('.g-canvas').querySelector('.g-panel');
    return p && !p.hidden && p.getBoundingClientRect().width ? p : null; });
  await new Promise(res => setTimeout(res, 400));
  const p = panel.getBoundingClientRect(), c = nodes[0].querySelector('.g-card').getBoundingClientRect();
  return {svg: getComputedStyle(svg).direction, n: nodes.length, outside,
          canvas: [canvas.left, canvas.right], panel: [p.left, p.right], card: [c.left, c.right]};"""


@pytest.mark.parametrize("code", ["he", "en"])
def test_a_graph_draws_left_to_right_with_its_panel_mirrored(served, monkeypatch, tmp_path, code):  # noqa: F811
    page = _open(served, monkeypatch, tmp_path, code, "/#catalog/gitleaks/graph")
    try:
        v = page.js(GRAPH)
        _shot(page, f"graph-{code}")
    finally:
        page.close()
        page.quit()
    assert v["svg"] == "ltr" and v["n"] >= 1 and v["outside"] == [], v
    left, right = v["canvas"]
    mid = (left + right) / 2
    if code == "he":
        assert v["panel"][1] < mid and v["panel"][0] - left < 20, v
    else:
        assert v["panel"][0] > mid and right - v["panel"][1] < 20, v
    # The chosen step is brought clear of its details.
    assert v["card"][0] >= v["panel"][1] or v["card"][1] <= v["panel"][0], v


# Records, on every frame for ms, the drawer's inline-start edge (its left, or its right right to
# left), whether it is shown, and the scrim's opacity: window.__drawer.
SAMPLE = """window.__drawer = []; const end = performance.now() + {ms};
  const rtl = document.documentElement.dir === 'rtl';
  (function look(){{ const s = document.querySelector('.side'), r = s.getBoundingClientRect(),
      sc = document.getElementById('scrim');
    window.__drawer.push({{edge: rtl ? innerWidth - r.right : r.left, shown: getComputedStyle(s).display !== 'none',
      scrim: Number(getComputedStyle(sc).opacity)}});
    if (performance.now() < end) requestAnimationFrame(look); }})(); return 1"""


# On a phone, the drawer slides in from its own edge (left, or right in Hebrew) and back out when
# closed, and the scrim fades with it; quickly (under a third of a second each way); once closed
# it is not shown at all. Opened and closed with real taps on the menu and close buttons.
@pytest.mark.parametrize("code", ["en", "he"])
def test_the_phone_drawer_slides_in_and_out(served, monkeypatch, tmp_path, code):  # noqa: F811
    page = _open(served, monkeypatch, tmp_path, code, width=390, height=844)
    try:
        page.js("await until(() => document.getElementById('menu').getClientRects().length); return 1")
        page.js(SAMPLE.format(ms=500))
        page.click("#menu")
        page.js("await new Promise(r => setTimeout(r, 600)); return 1")
        opening = page.js("return window.__drawer")
        _shot(page, f"phone-drawer-open-{code}")
        page.js(SAMPLE.format(ms=450))
        page.click("#closeNav")
        page.js("await new Promise(r => setTimeout(r, 550)); return 1")
        closing = page.js("return window.__drawer")
        gone = page.js("return getComputedStyle(document.querySelector('.side')).display")
        assert not page.errors, page.errors
    finally:
        page.close()
        page.quit()
    shown = [s for s in opening if s["shown"]]
    # (Its resting place: a little in from the screen's edge, as the theme draws it.)
    rest = shown[-1]["edge"]
    assert shown and 0 <= rest <= 16, opening[-3:]
    # On its way: off its edge at first, then in between, then in place.
    assert shown[0]["edge"] < rest - 100, shown[:3]
    between = [s for s in shown if rest - 250 < s["edge"] < rest - 10]
    assert len(between) >= 3, shown
    assert any(0.1 < s["scrim"] < 0.9 for s in shown) and shown[-1]["scrim"] == 1, shown
    # In place within about a quarter of a second of the first frame it showed.
    assert next(i for i, s in enumerate(shown) if abs(s["edge"] - rest) < 1) <= 22, shown
    # Out the same way, then not shown at all.
    out = [s for s in closing if s["shown"]]
    assert any(rest - 250 < s["edge"] < rest - 10 for s in out), closing
    assert not closing[-1]["shown"] and gone == "none", closing[-3:]
