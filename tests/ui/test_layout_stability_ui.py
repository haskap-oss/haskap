# tests/ui/test_layout_stability_ui.py
# Purpose: Checks in Chrome that the page holds still once drawn: the demo banner is in the page
#   as served, the run page's header, sidebar and Approve tab keep their places as their parts
#   arrive, and the two-second poll moves nothing: a sidebar row whose conversation or run did not
#   change is the same element afterwards, and the open run page is not drawn again.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real UI server over tests/support/github_world.py's world (a finished run awaiting approval,
# GitHub stood in). Layout shifts are the browser's own measure (PerformanceObserver,
# "layout-shift"); a click helper that aims at a place a moment before pressing is what a late
# shift breaks. No model is asked anything.

from __future__ import annotations

import pytest

from harness.decide import spec_session
from harness.ui import server
from tests.support import signin
from tests.support.browser import CHROME, Page
from tests.support.shots import shots_folder

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

SHOTS = shots_folder("layout-stability")
DEMO = "Demo: every run here is simulated."
# Records the page's layout shifts from its start (buffered) in __shifts: time, score, sources.
OBSERVE = ("window.__shifts = []; new PerformanceObserver(l => { for (const e of l.getEntries()) __shifts.push({"
           " t: Math.round(e.startTime), v: e.value, src: (e.sources || []).map(s => s.node ? (s.node.id || s.node.className"
           " || s.node.nodeName) + '' : '')}) }).observe({type: 'layout-shift', buffered: true}); return 1")
# Counts the sidebar's reads (GET /api/runs) in __reads.
COUNT_READS = ("window.__reads = 0; const real = window.fetch; window.fetch = (u, o) => {"
               " if (String(u).includes('/api/runs')) __reads++; return real(u, o); }; return 1")
# Waits for two more sidebar reads (the poll's), then for the page to draw what they brought.
TWO_POLLS = ("const n = __reads; await until(() => __reads >= n + 2, 15000);"
             " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
# The biggest single shift on a desktop: no part moves more than a few pixels as the page fills in.
SMALL = 0.005
# On a phone a line that wraps (the changed files, the totals) may grow when its part arrives: the
# shifts of the whole fill-in stay well under a noticeable one (0.1 is the browser makers' "good").
PHONE_TOTAL = 0.05


# Opens a signed-in page at width on the run's Approve tab, its parts drawn.
# Returns: the Page.
def _run_page(ui, tmp_path, width):
    page = Page(tmp_path / f"chrome-{width}", width, 900)
    signin.open_signed_in(page, ui, "/#run/run-1/approve")
    page.js("await until(() => document.querySelector('#thread [data-part=approve-review]')"
            " && document.querySelector('#list a.conv'), 30000); return 1")
    return page


# The demo banner is in the page as served, above everything, so it is there at the first paint.
# The run page and the sidebar fill in without moving what is drawn (on the desktop no shift bigger
# than SMALL; on a phone at most PHONE_TOTAL in all), and nothing moves at all after that.
def test_the_run_page_keeps_its_place_as_its_parts_arrive(ui, tmp_path):
    ui["state"].demo = DEMO
    served = server.page_bytes(DEMO).decode()
    assert -1 < served.index('<div class="demo-banner">' + DEMO) < served.index("<script")
    assert server.page_bytes().decode().count("demo-banner\">") == 0
    for width in (1280, 390):
        page = _run_page(ui, tmp_path, width)
        try:
            page.js(OBSERVE)
            page.js(COUNT_READS)
            page.js(TWO_POLLS)
            shifts = page.js("return __shifts")
            if width > 500:
                assert not [s for s in shifts if s["v"] > SMALL], (width, shifts)
            assert sum(s["v"] for s in shifts) <= PHONE_TOTAL, (width, shifts)
            assert page.js("return document.querySelectorAll('.demo-banner').length") == 1
            settled = len(shifts)
            page.js(TWO_POLLS)
            assert page.js("return __shifts").__len__() == settled, page.js("return __shifts")
            if SHOTS.parts:
                page.shot(SHOTS / f"run-approve-demo-{width}.png")
            assert not page.errors, page.errors
        finally:
            page.close()


# A poll that brings nothing new keeps every sidebar row and the run page's drawing as they are
# (the same elements); a poll that brings a new conversation adds its row and keeps the others.
# Opening the run from the sidebar moves nothing on the page by more than SMALL.
def test_the_poll_keeps_what_did_not_change(ui, tmp_path):
    page = _run_page(ui, tmp_path, 1280)
    try:
        page.js(COUNT_READS)
        page.js("window.__kept = [...document.querySelectorAll('#list a.conv, #jobs a.conv')];"
                " window.__pg = document.querySelector('#thread .page'); return __kept.length")
        page.js(TWO_POLLS)
        same = ("return __kept.every(r => r.isConnected) && document.querySelector('#thread .page') === __pg"
                " && [...document.querySelectorAll('#list a.conv, #jobs a.conv')].every(r => __kept.includes(r))")
        assert page.js(same), "a poll that brought nothing new drew the sidebar or the run again"
        root = ui["state"].tickets_root
        s = spec_session.Session(session_id=spec_session.new_session_id(), objective="Speed up the parser")
        spec_session.append(s, "human", "Speed up the parser", request_id="r-" + s.session_id)
        spec_session.save(s, root)
        page.js(f"await until(() => document.querySelector('#list a.conv[data-id=\"{s.session_id}\"]'), 15000); return 1")
        assert page.js("return __kept.every(r => r.isConnected) && document.querySelector('#thread .page') === __pg")
        page.click(f"#list a.conv[data-id=\"{s.session_id}\"]")
        page.js("await until(() => !document.querySelector('#thread [data-part=approve-review]')); return 1")
        page.js(OBSERVE.replace("buffered: true", "buffered: false"))
        page.click("#list a.conv[data-id=\"run-1\"]")
        page.js("await until(() => document.querySelector('#thread [data-part=approve-review]')); return 1")
        page.js(TWO_POLLS)
        shifts = page.js("return __shifts")
        assert not [x for x in shifts if x["v"] > SMALL], shifts
        assert not page.errors, page.errors
    finally:
        page.close()
