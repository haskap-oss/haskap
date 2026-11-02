# tests/ui/test_greetings.py
# Purpose: Checks the new conversation's heading: the catalogue of phrases by time of day, how
#   the next one is chosen, and the start page that shows it, at desktop and phone size.
# Used by: pytest (scripts/run_tests.py collects it); tests/ui/test_start_page.py imports
#   catalogue.
#
# The catalogue (harness/ui/page/greetings.js) is read as served: phrases for each time of day,
# each short, clean and unlike every other. Its functions run in Chrome:
# the hour boundaries and the shuffle bag over many picks. The start page runs on the
# stand-ins (the journey world) with the browser's clock replaced before the page's own script
# (Date, set per test): the heading is from the time of day's phrases, a new conversation (the
# New conversation button, the route back to the start page) chooses again and never the one
# just shown, typing, polls, redraws and a reload keep it, and the time of day is read again at
# each new conversation, also across midnight. The heading wraps on a phone, the composer keeps
# its own accessible name, and no provider is asked anything. HASKAP_TEST_SHOTS=<dir> keeps
# screenshots of early, normal and late at desktop and phone size.

from __future__ import annotations

import itertools
import json
import re

import pytest

from harness.ui import server
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

SHOTS = shots_folder("greetings")
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
LONGEST = 72
# The time of day for each local hour, written out here rather than read from the module.
HOURS = {h: "late" if h < 5 or h >= 22 else "early" if h < 11 else "normal" for h in range(24)}


# Returns: the text of harness/ui/page/greetings.js as the page serves it.
def _source() -> str:
    return (server.PAGE_PARTS / "greetings.js").read_text(encoding="utf-8")


# Returns: the phrases by time of day, read from the GREETINGS object in greetings.js.
def catalogue() -> dict[str, list[str]]:
    body = re.search(r"^const GREETINGS = \{(.*?)^\};", _source(), re.DOTALL | re.MULTILINE).group(1)
    return {kind: [json.loads(s) for s in re.findall(r'"(?:[^"\\]|\\.)*"', items)]
            for kind, items in re.findall(r"^  (\w+): \[(.*?)^  \],", body, re.DOTALL | re.MULTILINE)}


# The words of phrase p, lower case, apostrophes dropped.
def _words(p: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", p.lower().replace("’", "").replace("'", ""))


# The near-duplicate rule: word-set Jaccard similarity of 0.6 or more, or a shared run of four
# words. Returns: the pairs of phrases that break it.
def _near_duplicates(phrases: list[str]) -> list[tuple[str, str, float]]:
    def runs(ws):
        return {tuple(ws[i:i + 4]) for i in range(len(ws) - 3)}
    out = []
    for a, b in itertools.combinations(phrases, 2):
        wa, wb = _words(a), _words(b)
        sim = len(set(wa) & set(wb)) / len(set(wa) | set(wb))
        if sim >= 0.6 or runs(wa) & runs(wb):
            out.append((a, b, round(sim, 2)))
    return out


# ------------------------------------------------------------------ the catalogue

# Phrases for exactly the three times of day, none empty, all different (also by case and end mark).
def test_the_catalogue_has_the_three_times_of_day_and_no_repeats():
    cat = catalogue()
    assert sorted(cat) == ["early", "late", "normal"] and all(cat.values())
    every = [p for v in cat.values() for p in v]
    assert len(set(every)) == len(every)
    assert len({p.lower().rstrip(".?!") for p in every}) == len(every), "two differ only by case or end mark"


# Each phrase is one short heading: not empty, no surrounding space, no dash used as a break
# (em dash, en dash, " - " or " -- "), single spaces, ending in a full stop or a question mark,
# straight quotes not mixed with curly ones.
def test_every_phrase_is_short_and_clean():
    for p in (p for v in catalogue().values() for p in v):
        assert p and p == p.strip() and len(p) <= LONGEST, (len(p), p)
        assert not re.search("[–—]| -+ ", p), f"a dash: {p}"
        assert "  " not in p and "'" not in p and '"' not in p, p
        assert p[0].isupper() and p[-1] in ".?", p


# No two phrases are near-duplicates, within a time of day or across them.
def test_no_two_phrases_are_near_duplicates():
    every = [p for v in catalogue().values() for p in v]
    assert not _near_duplicates(every)


# The rule itself catches a near-duplicate pair and a shared four-word run.
def test_the_near_duplicate_rule_catches_close_pairs():
    assert _near_duplicates(["What shall we build today?", "What shall we build now?"])
    assert _near_duplicates(["Rome was not built quickly.", "A feature was not built quickly at all."])
    assert not _near_duplicates(["Rise and refactor.", "New day, new diff."])


# The hours that divide the day are in one place, the catalogue's module, which holds no
# drawing and asks nothing of the network; the page reads the browser's own clock.
def test_the_boundaries_are_in_one_place_and_the_module_draws_nothing():
    src = _source()
    page = server.INDEX.read_text(encoding="utf-8")
    assert src.count("const GREETING_STARTS = [['early', 5], ['normal', 11], ['late', 22]];") == 1
    assert "GREETING_STARTS" not in page
    for bad in ("document", "el(", "fetch(", "XMLHttpRequest", "localStorage", "sessionStorage", "http"):
        assert bad not in src, bad
    heading = page[page.index("function welcomeHeading(){"):page.index("function renderWelcome(){")]
    assert "greetingKind(new Date().getHours())" in heading
    assert "fetch(" not in heading and "api(" not in heading and "post(" not in heading


# --------------------------------------------------------------- chosen in a browser

# The module's functions, run in Chrome on a blank page: the time of day at every hour and at
# the boundary minutes, and the shuffle bag over many picks (with Math.random and with
# fixed random numbers that would put the same phrase first again): never the phrase just
# shown, none of the last ten again, each bag a whole round of its phrases, and a state kept
# as JSON (as the page keeps it), left by an older catalogue, or shared with another tab
# whose bag still holds the phrase just shown, still works.
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_time_of_day_and_the_shuffle_bag(tmp_path):
    from tests.support.browser import Page

    page = Page(tmp_path / "chrome")
    try:
        got = page.js(_source() + """
          const kinds = [...Array(24).keys()].map(h => greetingKind(h));
          const at = ['04:59', '05:00', '10:59', '11:00', '21:59', '22:00', '23:59', '00:00']
            .map(t => { const [h, m] = t.split(':').map(Number);
              return [t, greetingKind(new Date(2026, 9, 18, h, m, 59).getHours())]; });
          const rounds = {};
          for (const kind of Object.keys(GREETINGS)) {
            const n = GREETINGS[kind].length, out = [];
            for (const rand of [Math.random, () => 0, () => 0.999999, (() => { let i = 0; return () => (i++ % 7) / 7; })()]) {
              let state = {}, prev = '', gap = 1e9, repeat = 0, whole = true; const last = {};
              for (let i = 0; i < n * 6; i++) {
                state = JSON.parse(JSON.stringify(state));
                const t = greetingNext(state, kind, rand);
                if (t === prev) repeat++;
                if (t in last) gap = Math.min(gap, i - last[t]);
                last[t] = i; prev = t;
              }
              const s2 = {};
              for (let r = 0; r < 3; r++) {
                const seen = new Set([...Array(n)].map(() => greetingNext(s2, kind, rand)));
                if (seen.size !== n) whole = false;
              }
              out.push({repeat, gap, whole, shown: Object.keys(last).length});
            }
            const stale = {bags: {[kind]: ['Not a phrase any more.']}, recent: 'broken'};
            const odd = greetingNext(stale, kind);
            // Two tabs share the bags: the other tab's bag may still hold the phrase just shown here.
            const [p0, p1] = GREETINGS[kind];
            const shared = greetingNext({bags: {[kind]: [p0, p1]}, recent: {[kind]: [p0]}}, kind);
            rounds[kind] = {n, out, stale: GREETINGS[kind].includes(odd), shared: shared === p1};
          }
          return {kinds, at, rounds, recent: GREETING_RECENT};""")
        assert not page.errors, page.errors
    finally:
        page.close()
    assert got["kinds"] == [HOURS[h] for h in range(24)]
    assert got["at"] == [["04:59", "late"], ["05:00", "early"], ["10:59", "early"], ["11:00", "normal"],
                         ["21:59", "normal"], ["22:00", "late"], ["23:59", "late"], ["00:00", "late"]]
    assert got["recent"] >= 5
    for kind, r in got["rounds"].items():
        assert r["stale"] and r["shared"], kind
        for o in r["out"]:
            assert o["repeat"] == 0 and o["gap"] > got["recent"], (kind, o)
            assert o["whole"] and o["shown"] == r["n"], (kind, o)


# ------------------------------------------------------------------ the start page

# Replaces the page's Date before its own script runs: the clock reads the time set last
# (window.__setClock(h, m, s), kept in this tab's sessionStorage across a reload) and runs on
# from there; the first page starts at `h`:`m`.
def _fake_clock(h: int, m: int) -> str:
    return """(() => {
      const Real = Date;
      let base = new Real(2026, 9, 18, HOUR, MINUTE, 0).getTime(), at = Real.now();
      try { const kept = Number(sessionStorage.getItem('__fakeclock')); if (kept) base = kept; } catch (e) {}
      class FakeDate extends Real {
        constructor(...a) { if (a.length) super(...a); else super(base + Real.now() - at); }
        static now() { return base + Real.now() - at; }
      }
      window.Date = FakeDate;
      window.__setClock = (h, m, s, day) => { base = new Real(2026, 9, day || 18, h, m, s || 0).getTime(); at = Real.now();
        try { sessionStorage.setItem('__fakeclock', String(base)); } catch (e) {} };
    })();""".replace("HOUR", str(h)).replace("MINUTE", str(m))


# The start page's heading and what is around it, read from the page.
HEADING = """
  const w = document.querySelector('#thread [data-part=welcome]'), h = w && w.querySelector('h2');
  const cs = h ? getComputedStyle(h) : {};
  return {text: h ? h.textContent : '', part: h ? h.dataset.part : '',
    order: w ? [...w.children].map(c => c.dataset.appearanceRegion || c.tagName) : [],
    intro: h ? !!h.closest('[data-appearance-region=intro]') && !!h.closest('[data-appearance-region=intro]').querySelector('[data-brand-logo], .mark') : false,
    size: cs.fontSize, animation: cs.animationName, transition: cs.transitionDuration,
    hour: new Date().getHours(), kind: view.kind, hash: location.hash};
"""


# The accessible name Chrome gives the composer's text box.
def _input_name(page) -> str:
    root = page.call("DOM.getDocument")["result"]["root"]["nodeId"]
    node = page.call("DOM.querySelector", nodeId=root, selector="#input")["result"]["nodeId"]
    ax = page.call("Accessibility.getPartialAXTree", nodeId=node, fetchRelatives=False)["result"]["nodes"]
    return ax[0]["name"]["value"]


# Waits for the start page drawn after the one marked last (a new <h2>) and returns its heading.
def _drawn(page) -> dict:
    page.js("await until(() => { const h = document.querySelector('#thread [data-part=welcome] h2');"
            " return h && h !== window.__h && ghLoaded && metaLoaded; });"
            " window.__h = document.querySelector('#thread [data-part=welcome] h2'); return 1")
    return page.js(HEADING)


# Presses New conversation as a person does (on a phone, from the menu) and returns the new heading.
def _new_conversation(page, phone: bool) -> dict:
    if phone:
        page.click("#menu")
        page.js("await until(() => document.body.classList.contains('nav-open')); return 1")
    page.click("#newchat")
    return _drawn(page)


# Takes a screenshot of the viewport named name when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if SHOTS.name:
        page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 200)); return 1")
        page.shot(SHOTS / f"{name}.png")


# At each size: the heading is an early phrase at 07:30 and stays through typing, polls,
# redraws and a reload; New conversation chooses a different one each time (none of the
# last ten again); after the clock moves on, the heading on screen stays and the next new
# conversation reads the time again (normal at 13:00, late at 23:00, and at each boundary
# minute); across midnight and across 05:00 the heading stays until the next new
# conversation, which takes the new hour's phrases. Going elsewhere and back with the
# browser's Back chooses again. The logo, heading and steps keep their order and size, the
# heading neither moves nor fades, every phrase wraps inside a phone's width, and the text
# box is still called "Message". The provider stand-in sees no request.
@pytest.mark.parametrize("size", list(SIZES))
@pytest.mark.browser
@pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")
def test_the_start_page_greets_by_the_time_of_day(journey, tmp_path, size):
    from tests.support import signin
    from tests.support.browser import Page

    cat = catalogue()
    provider = journey["isolation"]["provider_standin"]
    phone = size == "phone"
    page = Page(tmp_path / "chrome", *SIZES[size])
    try:
        page.call("Page.enable")
        added = page.call("Page.addScriptToEvaluateOnNewDocument", source=_fake_clock(7, 30))
        assert "error" not in added, added
        signin.open_signed_in(page, journey)
        first = _drawn(page)
        name = _input_name(page)
        _shot(page, f"{size}-early")

        # Typing, the two-second poll, a redraw of the steps or the whole page, the page coming
        # back into view and the start page's data read again: the same words.
        page.click("#input")
        page.type("Make the totals add up")
        page.js("await poll(); paintSteps(); await render(); await loadMeta(); await loadGithub();"
                " document.dispatchEvent(new Event('visibilitychange'));"
                " await new Promise(r => setTimeout(r, 2500)); return 1")
        kept = page.js(HEADING)

        # A reload of the page is the same start page.
        page.goto(journey["base"] + "/")
        reloaded = _drawn(page)

        # New conversation, many times: always another early phrase, none of the last ten again.
        early = [_new_conversation(page, phone) for _ in range(12)]

        # The clock moves to 13:00: the heading on screen stays; the next new conversation reads it.
        page.js("__setClock(13, 0); await poll(); await render(); return 1")
        stayed = page.js(HEADING)
        normal = _new_conversation(page, phone)
        _shot(page, f"{size}-normal")
        page.js("__setClock(23, 0); return 1")
        late = _new_conversation(page, phone)
        _shot(page, f"{size}-late")
        name_late = _input_name(page)

        # Each boundary minute, read at the new conversation.
        edges = {}
        for t in ("04:59", "05:00", "10:59", "11:00", "21:59", "22:00", "23:59", "00:00"):
            h, m = map(int, t.split(":"))
            page.js(f"__setClock({h}, {m}, 1); return 1")
            edges[t] = _new_conversation(page, phone)

        # Across midnight, then across 05:00: kept on screen, chosen again at the next one.
        crossings = []
        for h, m, day in ((23, 59, 18), (4, 59, 19)):
            page.js(f"__setClock({h}, {m}, 58, {day}); return 1")
            before = _new_conversation(page, phone)
            page.js(f"await until(() => new Date().getHours() === {(h + 1) % 24}, 5000);"
                    " await poll(); await render(); return 1")
            after_redraw = page.js(HEADING)
            crossings.append((before, after_redraw, _new_conversation(page, phone)))

        # Elsewhere and back with the browser's Back: chosen again.
        was = page.js(HEADING)
        page.js("open('settings', 'providers'); await until(() => location.hash.startsWith('#settings'));"
                " history.back(); return 1")
        back = _drawn(page)

        # Every phrase, wrapped on the page as drawn now: inside the screen's width.
        fits = page.js("""const h = document.querySelector('#thread [data-part=welcome] h2'), keep = h.textContent;
          const out = [], line = parseFloat(getComputedStyle(h).lineHeight) || 1; let most = 0;
          for (const p of PHRASES) { h.textContent = p;
            const r = h.getBoundingClientRect(); most = Math.max(most, Math.round(r.height / line));
            if (document.documentElement.scrollWidth > innerWidth || r.left < 0 || r.right > innerWidth
                || h.scrollWidth > h.clientWidth || document.getElementById('chat').scrollWidth > document.getElementById('chat').clientWidth)
              out.push(p); }
          h.textContent = keep; return {out, most};""".replace("PHRASES", json.dumps([p for v in cat.values() for p in v])))
        assert not page.errors, page.errors
    finally:
        page.close()

    # Early at 07:30, drawn as the old heading was: logo, heading, steps; same size; still.
    assert first["text"] in cat["early"] and first["part"] == "greeting", first
    # The greeting sits with the logo in the introduction, ahead of the setup steps (their
    # order and the heading's size are the person's Appearance choices; these are the defaults).
    assert first["intro"] and first["order"][:2] == ["intro", "setup"], first
    assert float(first["size"].rstrip("px")) >= 24 and first["animation"] == "none" and first["transition"] == "0s", first
    assert kept["text"] == first["text"], (first, kept)
    assert reloaded["text"] == first["text"], (first, reloaded)
    shown = [first["text"], *(e["text"] for e in early)]
    assert all(t in cat["early"] for t in shown), shown
    assert all(shown[i] not in shown[max(0, i - 10):i] for i in range(1, len(shown))), shown
    assert stayed["text"] == shown[-1] and stayed["hour"] == 13, stayed
    assert normal["text"] in cat["normal"] and late["text"] in cat["late"], (normal, late)
    assert {t: e["text"] in cat[HOURS[int(t[:2])]] for t, e in edges.items()} == dict.fromkeys(edges, True), edges
    for before, after_redraw, after in crossings:
        assert after_redraw["text"] == before["text"], (before, after_redraw)
    (b1, _, a1), (b2, _, a2) = crossings
    assert b1["text"] in cat["late"] and a1["text"] in cat["late"] and a1["text"] != b1["text"], crossings[0]
    assert a1["hour"] == 0
    assert b2["text"] in cat["late"] and a2["text"] in cat["early"] and a2["hour"] == 5, crossings[1]
    assert back["kind"] == "none" and back["text"] != was["text"] and back["text"] in cat["early"], (was, back)
    assert not fits["out"], fits
    assert fits["most"] <= (3 if phone else 2), fits
    assert name == name_late == "Message"
    assert not provider.seen and not provider.posts, (provider.seen, provider.posts)
