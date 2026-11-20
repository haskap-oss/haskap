# tests/voice/test_sources_on_stage_ui.py
# Purpose: Checks the Researcher's Sources card on a voice call's stage in the real page in
#   headless Chrome, with the real Excalidraw build: the person invites the Researcher, it
#   answers (a scripted session over stand-in engines), Haskap shows its card on the stage and
#   circles a source by its anchor (source:2), and the circle lands around that source's row; at
#   a phone's width in the dark theme the card fits the stage.
# Used by: pytest (scripts/run_tests.py collects it). Run on its own (one browser file at a time).
#   The stage's tools come from tests/voice/test_voice_call_stage_ui.py's fixture (installed once
#   from their pinned tarballs; without a connection the file is skipped).

from __future__ import annotations

import pytest

from harness.haskap_agents import planner, researcher
from harness.voice import call, call_route
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener
from tests.haskap_agents.test_researcher import GOOD, Engines
from tests.support import browser, owner_auth_world, signin
from tests.voice.test_voice_call_stage_ui import tools  # noqa: F401
from tests.voice.test_voice_call_ui import Engine, _shot, _until

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]


@pytest.fixture
def world(tools, monkeypatch):  # noqa: F811
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tools))
    monkeypatch.setattr(call_route, "ready", lambda: None)
    monkeypatch.setattr(researcher, "ENGINES", Engines())
    eng = Engine()
    monkeypatch.setattr(call, "make_engine", lambda: eng)
    op, _made = opener(
        [[("text", "Hello! What would you like to do?")]],
        # The Researcher's turn on the call, then Haskap's (its call session).
        [[("call", "quick_answer", {"question": "How hardy is haskap?"}),
          ("call", "give_answer", GOOD), ("text", "")]],
        [[("call", "share_on_stage", {"what": "sources"}),
          ("call", "draw_on_stage", {"shape": "circle", "at": "source:2"}),
          ("text", "The Researcher found it is hardy to about minus forty-six.")]])
    agents = call.Agents
    monkeypatch.setattr(call, "Agents", lambda: agents(opener=op))
    v = planner.start("I want to grow haskap berries", CLAUDE, opener=op)
    yield {"cid": v["id"], "engine": eng}
    for c in list(call.CALLS.values()):
        c.ended = True
    call.CALLS.clear()


INK = "return (window.HaskapCall.current().inks[{key!r}] || []).map(e => [e.type, e.x, e.y, e.width, e.height])"
# A source's row of the card on the stage, in the ink layer's own pixels.
ROW = """const w = document.querySelector('[data-part=vc-wrap]').getBoundingClientRect();
  const r = document.querySelector('.vc-shown [data-part=sources-list] li[data-n="%s"]').getBoundingClientRect();
  return [r.left - w.left, r.top - w.top, r.width, r.height];"""


def test_haskap_shows_the_researchers_sources_and_points_at_one(auth, world, tmp_path):
    cid, eng = world["cid"], world["engine"]
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1280, height=900, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required"))
    try:
        signin.open_signed_in(page, auth.base, session=session)
        page.js(f"location.hash = '#planner/{cid}'; await until(() => document.querySelector("
                "'[data-part=agent-conversation]'), 30000); await until(() => window.HaskapCall, 30000);"
                f" window.HaskapCall.start({cid!r}); return 1", timeout=60)
        _until(page, "document.querySelectorAll('.vcall .vc-tile').length === 2")
        eng.segments.put(b"Invite the Researcher: how hardy is haskap?")
        _until(page, "!!document.querySelector('.vc-shown [data-part=sources-card] [data-part=sources-list] li')", 60000)
        answer = planner.get(cid)["answers"][-1]
        key = f"sources:{answer['id']}"
        _until(page, f"(window.HaskapCall.current().inks[{key!r}] || []).some(e => e.type === 'ellipse')", 30000)
        row = page.js(ROW % "2")
        ell = next(e for e in page.js(INK.format(key=key)) if e[0] == "ellipse")
        # The circle is around the second source's row.
        assert ell[1] <= row[0] and ell[2] <= row[1] and ell[1] + ell[3] >= row[0] + row[2] \
            and ell[2] + ell[4] >= row[1] + row[3], (ell, row)
        cites = page.js("return [...document.querySelectorAll('.vc-shown [data-part=source-cite]')]"
                        ".map(a => a.getAttribute('href'))")
        assert cites and all(c.startswith("https://") for c in cites), cites
        _shot(page, "stage-sources")
        # A phone's width in the dark theme: the card fits the stage.
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        page.size(390, 844)
        fit = page.js("await new Promise(r => setTimeout(r, 400)); const c = document.querySelector("
                      "'.vc-shown [data-part=sources-card]').getBoundingClientRect(); return "
                      "[document.documentElement.scrollWidth, c.right, c.width]")
        assert fit[0] <= 390 and fit[1] <= 390 and fit[2] > 200, fit
        _shot(page, "stage-sources-phone-dark")
        assert not page.errors, page.errors
    finally:
        page.close()
