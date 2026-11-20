# tests/voice/test_voice_call_stage_ui.py
# Purpose: Checks the voice call's stage in the real page in headless Chrome, with the real Excalidraw and reveal.js builds: Haskap's anchored arrow and circle land on the plan's nodes; its cue marks draw and page as the sentence after them plays, and a barge-in leaves the rest unfired; its deck is presented and paged (and the person pages it), each slide keeping its own ink; the deck and the ink are cards of the chat, and the deck presents again from there; at a phone's width and in a dark theme.
# Used by: pytest (scripts/run_tests.py collects it). Run on its own (one browser file at a time).
#
# The stage's tools are installed once for this file from their pinned tarballs (a download of
# about 15 MB, each checked by its sha256) into a folder of the test's own; without a connection
# the file is skipped. The rest are the stand-ins of tests/voice/test_voice_call_ui.py: a tone per
# sentence, the test saying when the person talks, fake host sessions on the real planner.
# HASKAP_VOICE_SHOTS=<folder> keeps screenshots.

from __future__ import annotations

import pytest

from harness.haskap_agents import groupchat, planner
from harness.voice import call, call_route, stage
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener
from tests.support import browser, owner_auth_world, signin
from tests.voice.test_voice_call_ui import Engine, _shot, _until

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]

DECK = ("# The login fix\n\n## Why\n- People cannot log in\n\n## The plan\n[[embed plan]]\n\n"
        "## Next\n- Approve the run\n")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    import os

    root = tmp_path_factory.mktemp("stage-toolchains")
    old = os.environ.get("HASKAP_TOOLCHAINS")
    os.environ["HASKAP_TOOLCHAINS"] = str(root)
    try:
        stage.install()
    except Exception as exc:  # noqa: BLE001 - no connection here: skipped, said why
        pytest.skip(f"the stage's tools could not be installed here: {exc}")
    finally:
        if old is None:
            os.environ.pop("HASKAP_TOOLCHAINS", None)
        else:
            os.environ["HASKAP_TOOLCHAINS"] = old
    return root


@pytest.fixture
def world(tools, monkeypatch):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tools))
    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    monkeypatch.setattr(call_route, "ready", lambda: None)
    eng = Engine()
    monkeypatch.setattr(call, "make_engine", lambda: eng)
    op, _made = opener(
        [[("call", "propose_task", TASK), ("text", "Proposed.")]],
        [[("call", "share_on_stage", {"what": "plan"}),
          ("call", "draw_on_stage", {"shape": "arrow", "at": "node:superpowers",
                                     "to": "node:gitleaks", "label": "add art first"}),
          ("text", "Here is the plan. [[circle node:gitleaks]] Gitleaks checks it for secrets.")],
         [("call", "present_deck", {"markdown": DECK}),
          ("text", ("First, why. [[slide 2]] Then the plan. [[underline region:title]] It has "
                    "two steps. [[slide 3]] Last, what you approve."))]])
    agents = call.Agents
    monkeypatch.setattr(call, "Agents", lambda: agents(opener=op))
    v = planner.start("Fix my login bug", CLAUDE, opener=op)
    yield {"cid": v["id"], "engine": eng}
    for c in list(call.CALLS.values()):
        c.ended = True
    call.CALLS.clear()


# The page's own copy of an ink layer's elements (as Excalidraw drew them and posted them back).
INK = "return (window.HaskapCall.current().inks[{key!r}] || []).map(e => [e.type, e.x, e.y, e.width, e.height, (e.points || []).slice(-1)[0] || null])"
# A plan node's rectangle (its step's entry name) in the ink layer's own pixels.
NODE = """const w = document.querySelector('[data-part=vc-wrap]').getBoundingClientRect();
  const li = [...document.querySelectorAll('.vc-shown [data-part=plan-steps] li')].find(x => x.dataset.entry === %r);
  const r = li.querySelector('b').getBoundingClientRect(); return [r.left - w.left, r.top - w.top, r.width, r.height];"""


def test_haskap_presents_on_the_stage(auth, world, tmp_path):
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

        # The plan, with Haskap's arrow from its tool, laid out on the two nodes.
        eng.segments.put(b"Show me the plan.")
        _until(page, "!!document.querySelector('.vc-shown [data-part=plan-card] [data-part=plan-steps] li')", 30000)
        _until(page, "(window.HaskapCall.current().inks['plan'] || []).some(e => e.type === 'arrow')", 30000)
        sup = page.js(NODE % "superpowers")
        git = page.js(NODE % "gitleaks")
        arrow = next(e for e in page.js(INK.format(key="plan")) if e[0] == "arrow")
        start = (arrow[1], arrow[2])
        end = (arrow[1] + arrow[5][0], arrow[2] + arrow[5][1])
        # It starts at the Superpowers step and ends at the gitleaks step, beside each.
        assert sup[1] - 4 <= start[1] <= sup[1] + sup[3] + 4 and abs(start[0] - sup[0]) < 20, (start, sup)
        assert git[1] - 4 <= end[1] <= git[1] + git[3] + 4 and abs(end[0] - git[0]) < 20, (end, git)
        # Its circle is a cue: drawn as the sentence after it plays, around the gitleaks node.
        _until(page, "(window.HaskapCall.current().inks['plan'] || []).some(e => e.type === 'ellipse')", 30000)
        assert page.js("return window.HaskapCall.current().caption.text") == \
            "Gitleaks checks it for secrets."
        ell = next(e for e in page.js(INK.format(key="plan")) if e[0] == "ellipse")
        assert ell[1] <= git[0] and ell[2] <= git[1] and ell[1] + ell[3] >= git[0] + git[2] \
            and ell[2] + ell[4] >= git[1] + git[3], (ell, git)
        assert page.js("return document.querySelector('[data-part=vc-legend]').textContent") == "Haskap"
        _shot(page, "stage-plan")

        # The deck: presented, paged by Haskap's cues as it speaks; a barge-in stops the rest.
        eng.segments.put(b"Present it.")
        _until(page, "!!document.querySelector('[data-part=vc-deck]')", 30000)
        _until(page, "window.HaskapCall.current().slideNow === 2", 30000)
        deck = page.js("return window.HaskapCall.current().view.stage.deck")
        _until(page, f"(window.HaskapCall.current().inks['deck:{deck}:2'] || []).some(e => e.type === 'line')", 30000)
        eng.talking.set()
        _until(page, "/You started talking/.test(document.querySelector('[data-part=vc-pill] span').textContent)", 10000)
        eng.talking.clear()
        page.js("await new Promise(r => setTimeout(r, 3000)); return 1", timeout=20)
        assert page.js("return window.HaskapCall.current().slideNow") == 2      # [[slide 3]] never fired
        assert call.get(cid).slide == 2
        _shot(page, "stage-deck")
        # The person pages: slide 1 has no ink; slide 2's comes back.
        page.click("[data-vc=slide-back]")
        _until(page, "document.querySelector('[data-part=vc-slide]').textContent === '1 of 3'")
        assert call.get(cid).slide == 1
        assert not page.js("return document.querySelector('[data-part=vc-legend]')")
        page.click("[data-vc=slide-next]")
        _until(page, "!!document.querySelector('[data-part=vc-legend]')")
        assert page.js("return window.HaskapCall.current().inkShown") == f"deck:{deck}:2"

        # Dark theme and a phone's width: the stage fits, its frames are told the theme.
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        assert page.js("return window.HaskapCall.current().themeVars().dark") is True
        page.size(390, 844)
        fit = page.js("await new Promise(r => setTimeout(r, 400)); const d = document.querySelector("
                      "'[data-part=vc-deck]').getBoundingClientRect(); return [document.documentElement"
                      ".scrollWidth, d.right, d.width]")
        assert fit[0] <= 390 and fit[1] <= 390 and fit[2] > 200, fit
        _shot(page, "stage-phone-dark")
        page.size(1280, 900)
        page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")

        # Leave: the deck and the ink are cards of the chat; the deck presents again from there.
        page.click("[data-vc=leave]")
        _until(page, "!document.querySelector('.vcall')")
        _until(page, "!!document.querySelector('[data-part=np-deck]') && !!document.querySelector('[data-part=np-ink] img')", 20000)
        page.click("[data-part=np-deck-present]")
        _until(page, "!!document.querySelector('[data-part=vc-present] iframe')")
        _until(page, "/Slide 1 of 3/.test(document.querySelector('[data-part=vc-present] p').textContent)", 20000)
        _shot(page, "stage-present-again")
        assert not page.errors, page.errors
    finally:
        page.close()
