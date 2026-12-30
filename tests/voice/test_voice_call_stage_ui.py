# tests/voice/test_voice_call_stage_ui.py
# Purpose: Checks the voice call's stage in the real page in headless Chrome, with the real Excalidraw and reveal.js builds: Haskap's anchored arrow and circle land on the plan's nodes (the step's line, or its card in the plan's graph while the graph is in view) and stay on them when the page is resized to a phone's width and back; its cue marks draw and page as the sentence after them plays, and a barge-in leaves the rest unfired; its deck is presented and paged (and the person pages it), each slide keeping its own ink; a slide shows the real plan card as a picture and the plan's graph as vector, made once and not again when paging or presenting again, with ink landing on the step in them; the deck and the ink are cards of the chat, and the deck presents again from there; the frames load only their own files; at a phone's width and in a dark theme.
# Used by: pytest (scripts/run_tests.py collects it). Run on its own (one browser file at a time).
#
# The stage's tools are installed once for this file from their pinned tarballs (a download of
# about 15 MB, each checked by its sha256) into a folder of the test's own; without a connection
# the file is skipped. The rest are the stand-ins of tests/voice/test_voice_call_ui.py: a tone per
# sentence, the test saying when the person talks, fake host sessions on the real planner.
# HASKAP_VOICE_SHOTS=<folder> keeps screenshots.

from __future__ import annotations

import json
import re
import time
from pathlib import Path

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
# A deck with the real plan card as a picture, the plan's graph as vector, and the simple diagram.
REAL = ("# The plan in detail\n\n## The steps\n[[embed plan card]]\n\n## How it runs\n"
        "[[embed plan graph]]\n\n## The gist\n[[embed plan]]\n")
FRAME = Path(__file__).resolve().parents[2] / "harness" / "ui" / "stage_frame"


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


# A conversation with a proposed plan whose voice call runs Haskap's turns: each a list of
# scripted steps, one turn for each thing the person says. Its entries count as not installed
# whatever this checkout holds (a checkout with Superpowers' source fetched would count it
# installed): the plan card, and so where its graph is, is the same everywhere.
def _world(tools, monkeypatch, turns):
    from harness.entries import install

    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tools))
    monkeypatch.setattr(install, "installed", lambda entry: None)
    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    monkeypatch.setattr(call_route, "ready", lambda download=False: None)
    eng = Engine()
    monkeypatch.setattr(call, "make_engine", lambda: eng)
    op, _made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]], turns)
    agents = call.Agents
    monkeypatch.setattr(call, "Agents", lambda: agents(opener=op))
    v = planner.start("Fix my login bug", CLAUDE, opener=op)
    return {"cid": v["id"], "engine": eng}


def _end_calls():
    for c in list(call.CALLS.values()):
        c.ended = True
    call.CALLS.clear()


@pytest.fixture
def world(tools, monkeypatch):
    yield _world(tools, monkeypatch, [
        [("call", "share_on_stage", {"what": "plan"}),
         ("call", "draw_on_stage", {"shape": "arrow", "at": "node:superpowers",
                                    "to": "node:gitleaks", "label": "add art first"}),
         ("text", "Here is the plan. [[circle node:gitleaks]] Gitleaks checks it for secrets.")],
        [("call", "present_deck", {"markdown": DECK}),
         ("text", ("First, why. [[slide 2]] Then the plan. [[underline region:title]] It has "
                   "two steps. [[slide 3]] Last, what you approve."))]])
    _end_calls()


@pytest.fixture
def real_world(tools, monkeypatch):
    yield _world(tools, monkeypatch, [
        [("call", "share_on_stage", {"what": "plan"}), ("text", "Here is the plan.")],
        [("text", "[[circle node:gitleaks]] This is gitleaks in the graph.")],
        [("call", "present_deck", {"markdown": REAL}),
         ("text", ("First the steps. [[circle node:gitleaks]] Gitleaks checks for secrets. "
                   "[[slide 2]] Then how it runs. [[box node:gitleaks]] Here it is in the "
                   "graph."))]])
    _end_calls()


# A Chrome tab that also keeps every request the page and its frames start (DevTools'
# Network.requestWillBeSent), frames in processes of their own included.
class NetPage(browser.Page):
    def __init__(self, *a, **kw):
        self.requests: list[dict] = []
        super().__init__(*a, **kw)
        self.call("Network.enable")
        # Each frame in a process of its own waits for its Network.enable before it loads.
        self.call("Target.setAutoAttach", autoAttach=True, waitForDebuggerOnStart=True,
                  flatten=True)

    def call(self, method, timeout=120, **params):
        self._n += 1
        n = self._n
        self.ws.send(json.dumps({"id": n, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv(timeout=timeout))
            if msg.get("method") == "Runtime.exceptionThrown" and not msg.get("sessionId"):
                d = msg["params"]["exceptionDetails"]
                self.errors.append((d.get("exception") or {}).get("description") or d.get("text", ""))
            if msg.get("method") == "Target.attachedToTarget":
                for m2 in ("Network.enable", "Runtime.runIfWaitingForDebugger"):
                    self._n += 1
                    self.ws.send(json.dumps({"id": self._n, "method": m2,
                                             "sessionId": msg["params"]["sessionId"]}))
            if msg.get("method") == "Network.requestWillBeSent":
                p = msg["params"]
                self.requests.append({"url": p["request"]["url"], "doc": p.get("documentURL", ""),
                                      "session": msg.get("sessionId", "")})
            if msg.get("id") == n and not msg.get("sessionId"):
                return msg


def _open(page, auth, cid):
    signin.open_signed_in(page, auth.base, session=auth.sign_in())
    page.js(f"location.hash = '#planner/{cid}'; await until(() => document.querySelector("
            "'[data-part=agent-conversation]'), 30000); await until(() => window.HaskapCall, 30000);"
            f" window.HaskapCall.start({cid!r}); return 1", timeout=60)
    _until(page, "document.querySelectorAll('.vcall .vc-tile').length === 2")


# The page's own copy of an ink layer's elements (as Excalidraw drew them and posted them back).
INK = "return (window.HaskapCall.current().inks[{key!r}] || []).map(e => [e.type, e.x, e.y, e.width, e.height, (e.points || []).slice(-1)[0] || null, ((e.customData || {{}}).anc || {{}}).on || ''])"
# A plan node's rectangle (its step's entry name) in the ink layer's own pixels.
NODE = """const w = document.querySelector('[data-part=vc-wrap]').getBoundingClientRect();
  const li = [...document.querySelectorAll('.vc-shown [data-part=plan-steps] li')].find(x => x.dataset.entry === %r);
  const r = li.querySelector('b').getBoundingClientRect(); return [r.left - w.left, r.top - w.top, r.width, r.height];"""
# A card of the plan's graph (by its id) in the ink layer's own pixels.
CARD = """const w = document.querySelector('[data-part=vc-wrap]').getBoundingClientRect();
  const r = document.querySelector('.vc-shown [data-part=plan-workflow-graph] .g-node[data-node=%s]').getBoundingClientRect();
  return [r.left - w.left, r.top - w.top, r.width, r.height];"""
# Marks the ink's layouts so far (MARK), then waits until it has been laid out again since (and
# the graph has fitted itself: SETTLED).
MARK = "window.__n = window.HaskapCall.stats().relayouts; return 1"
SETTLED = ("await until(() => window.HaskapCall.stats().relayouts > window.__n, 10000);"
           " await new Promise(r => setTimeout(r, 1200)); return 1")


def _around(shape, r, slack=1.0):
    return (shape[1] <= r[0] + slack and shape[2] <= r[1] + slack
            and shape[1] + shape[3] >= r[0] + r[2] - slack
            and shape[2] + shape[4] >= r[1] + r[3] - slack)


def _resize(page, width, height):
    page.js(MARK)
    page.size(width, height)
    page.js(SETTLED, timeout=30)


def test_haskap_presents_on_the_stage(auth, world, tmp_path):
    cid, eng = world["cid"], world["engine"]
    auth.enroll()
    page = browser.Page(tmp_path / "profile", width=1280, height=780, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required"))
    try:
        _open(page, auth, cid)

        # The plan, with Haskap's arrow from its tool, laid out on the two nodes (looked at as text,
        # so on their steps' lines).
        page.js("wfChoose('text'); return 1")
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
        assert arrow[6] == "step"
        # Its circle is a cue: drawn as the sentence after it plays, around the gitleaks node.
        _until(page, "(window.HaskapCall.current().inks['plan'] || []).some(e => e.type === 'ellipse')", 30000)
        assert page.js("return window.HaskapCall.current().caption.text") == \
            "Gitleaks checks it for secrets."
        ell = next(e for e in page.js(INK.format(key="plan")) if e[0] == "ellipse")
        assert _around(ell, git), (ell, git)
        assert page.js("return document.querySelector('[data-part=vc-legend]').textContent") == "Haskap"
        _shot(page, "stage-plan")

        # Resized to a phone's width the card reflows: the ink is laid out again on its anchors
        # (not scaled with the page), and again back at 1280.
        for width, height in ((390, 844), (1280, 780)):
            _resize(page, width, height)
            sup, git = page.js(NODE % "superpowers"), page.js(NODE % "gitleaks")
            shapes = page.js(INK.format(key="plan"))
            ell = next(e for e in shapes if e[0] == "ellipse")
            arrow = next(e for e in shapes if e[0] == "arrow")
            assert _around(ell, git), (width, ell, git)
            end = (arrow[1] + arrow[5][0], arrow[2] + arrow[5][1])
            assert sup[1] - 4 <= arrow[2] <= sup[1] + sup[3] + 4, (width, arrow, sup)
            assert git[1] - 4 <= end[1] <= git[1] + git[3] + 4, (width, end, git)
            if width == 390:
                _shot(page, "stage-plan-phone")
        st = page.js("return window.HaskapCall.stats()")
        # A layout takes a few milliseconds, once a burst of resizes has settled.
        assert st["relayouts"] >= 2 and max(st["relayoutMs"]) < 50, st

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
        page.js(MARK)
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        assert page.js("return window.HaskapCall.current().themeVars().dark") is True
        page.size(390, 844)
        fit = page.js("await new Promise(r => setTimeout(r, 400)); const d = document.querySelector("
                      "'[data-part=vc-deck]').getBoundingClientRect(); return [document.documentElement"
                      ".scrollWidth, d.right, d.width]")
        assert fit[0] <= 390 and fit[1] <= 390 and fit[2] > 200, fit
        # The underline on the slide's title scaled with the slide.
        page.js(SETTLED, timeout=30)
        line = next(e for e in page.js(INK.format(key=f"deck:{deck}:2")) if e[0] == "line")
        assert line[1] + line[3] <= 390 and line[3] < fit[2], (line, fit)
        _shot(page, "stage-phone-dark")
        page.size(1280, 780)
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


def test_slides_show_the_real_card_and_graph_and_ink_finds_their_steps(auth, real_world, tmp_path):
    cid, eng = real_world["cid"], real_world["engine"]
    auth.enroll()
    page = NetPage(tmp_path / "profile", width=1280, height=900, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required"))
    try:
        _open(page, auth, cid)
        c = "window.HaskapCall.current()"

        # The plan, with its graph in the stage's view: node:gitleaks lands on gitleaks' card in
        # the graph, not its step's line.
        eng.segments.put(b"Show me the plan.")
        _until(page, "!!document.querySelector('.vc-shown [data-part=plan-workflow-graph] .g-node[data-node=\"wf:s2-gitleaks\"]')", 30000)
        _until(page, f"{c}.readyKey === {c}.contentKey", 20000)
        page.js("document.querySelector('.vc-shown [data-part=plan-workflow-graph]').scrollIntoView({block: 'center'});"
                " await new Promise(r => setTimeout(r, 600)); return 1")
        eng.segments.put(b"Point at gitleaks.")
        _until(page, "(window.HaskapCall.current().inks['plan'] || []).some(e => e.type === 'ellipse')", 30000)
        ell = next(e for e in page.js(INK.format(key="plan")) if e[0] == "ellipse")
        card = page.js(CARD % '"wf:s2-gitleaks"')
        assert ell[6] == "graph" and _around(ell, card), (ell, card)
        _shot(page, "stage-graph-node")
        # It stays on that card after resizing to a phone's width and back, or at the graph's edge while that does not show it.
        shown = """const g = document.querySelector('.vc-shown [data-part=plan-workflow-graph] .g-canvas').getBoundingClientRect(),
          r = document.querySelector('.vc-shown [data-part=plan-workflow-graph] .g-node[data-node="wf:s2-gitleaks"]').getBoundingClientRect();
          const w = Math.min(r.right, g.right) - Math.max(r.left, g.left), h = Math.min(r.bottom, g.bottom) - Math.max(r.top, g.top);
          return w > 0 && h > 0 && w * h >= 0.6 * r.width * r.height;"""
        for width, height in ((390, 844), (1280, 900)):
            _resize(page, width, height)
            ell = next((e for e in page.js(INK.format(key="plan")) if e[0] == "ellipse"), None)
            card = page.js(CARD % '"wf:s2-gitleaks"')
            if page.js(shown):
                assert ell[6] == "graph" and _around(ell, card, 2), (width, ell, card)
            else:
                # (The narrow graph does not show the card: small, at the graph's edge towards it, not lost out of sight.)
                whole = page.js("const w = document.querySelector('[data-part=vc-wrap]').getBoundingClientRect(), r = document.querySelector('.vc-shown [data-part=plan-workflow-graph] .g-canvas').getBoundingClientRect(); return [r.left - w.left, r.top - w.top, r.width, r.height]")
                mid = (ell[1] + ell[3] / 2, ell[2] + ell[4] / 2)
                assert width == 390 and ell[3] < 140 and ell[4] < 140, (width, ell)
                assert whole[0] <= mid[0] <= whole[0] + whole[2] and whole[1] <= mid[1] <= whole[1] + whole[3], (width, ell, whole)
            if width == 390:
                _shot(page, "stage-graph-node-phone")
                # (The ink lies over all that is shown, also what the stage scrolls to.)
                assert page.js("return document.querySelector('[data-part=vc-ink]').offsetHeight >= document.querySelector('.vc-shown').offsetHeight")
        assert _around(ell, card, 2), (ell, card)
        # As text there is no graph to point in: it is on the step's line.
        page.js(MARK)
        page.js("wfChoose('text'); return 1")
        page.js(f"{c}.scheduleRelayout(0); return 1")
        page.js(SETTLED, timeout=30)
        ell = next(e for e in page.js(INK.format(key="plan")) if e[0] == "ellipse")
        step = page.js(NODE % "gitleaks")
        assert _around(ell, step, 2), (ell, step)
        page.js("wfChoose('graph'); return 1")

        # The deck: slide 1 the real plan card as a picture, slide 2 the plan's graph as vector,
        # slide 3 the simple diagram. Each picture is made once.
        before = page.js("return window.HaskapCall.stats().pictures")
        eng.segments.put(b"Present it.")
        _until(page, "!!document.querySelector('[data-part=vc-deck]')", 30000)
        _until(page, f"({c}.deckAnchors || {{}}).slide === 1 && ({c}.deckAnchors.pics || []).some(p => p.form === 'card')", 30000)
        pics = page.js(f"const p = {c}.deckPictures; return Object.fromEntries(Object.entries(p).map(([k, v]) => [k, [v.w, v.h, v.png ? v.png.type : 'svg', Object.keys(v.regions.node)]]))")
        assert set(pics) == {"plan card", "plan graph"}, pics
        assert pics["plan card"][2] == "image/png" and pics["plan graph"][2] == "svg", pics
        assert {"1", "2", "superpowers", "gitleaks"} <= set(pics["plan card"][3]), pics
        assert {"1", "2", "superpowers", "gitleaks"} <= set(pics["plan graph"][3]), pics
        assert page.js("return window.HaskapCall.stats().pictures") == before + 2
        deck = page.js(f"return {c}.view.stage.deck")
        # Its circle lands on the gitleaks step in the card's picture (the second step, below the
        # first), where the picture shows on the slide.
        _until(page, f"({c}.inks['deck:{deck}:1'] || []).some(e => e.type === 'ellipse')", 30000)
        where = f"""const c = {c}, d = document.querySelector('[data-part=vc-deck]').getBoundingClientRect(),
          w = document.querySelector('[data-part=vc-wrap]').getBoundingClientRect();
          const p = c.deckAnchors.pics.find(x => x.form === %r), pic = c.deckPictures['plan ' + %r], k = p.w / pic.w;
          const r = pic.regions.node[%r]; return [d.left - w.left + p.x + r[0] * k, d.top - w.top + p.y + r[1] * k, r[2] * k, r[3] * k];"""
        on_card = page.js(where % ("card", "card", "gitleaks"))
        first = page.js(where % ("card", "card", "superpowers"))
        assert on_card[1] > first[1] + first[3] - 1, (on_card, first)
        assert page.js(where % ("card", "card", "2")) == on_card
        ell = next(e for e in page.js(INK.format(key=f"deck:{deck}:1")) if e[0] == "ellipse")
        assert ell[6] == "card" and _around(ell, on_card), (ell, on_card)
        _shot(page, "stage-deck-card")
        # Slide 2: the box lands on gitleaks' card in the slide's graph.
        _until(page, f"({c}.inks['deck:{deck}:2'] || []).some(e => e.type === 'rectangle')", 30000)
        on_graph = page.js(where % ("graph", "graph", "gitleaks"))
        box = next(e for e in page.js(INK.format(key=f"deck:{deck}:2")) if e[0] == "rectangle")
        assert box[6] == "graph" and _around(box, on_graph), (box, on_graph)
        _shot(page, "stage-deck-graph")

        # Paging (by the person) uses the pictures as made: none is made again.
        page.click("[data-vc=slide-next]")
        _until(page, "document.querySelector('[data-part=vc-slide]').textContent === '3 of 3'")
        page.click("[data-vc=slide-back]")
        _until(page, "document.querySelector('[data-part=vc-slide]').textContent === '2 of 3'")
        page.click("[data-vc=slide-back]")
        _until(page, "document.querySelector('[data-part=vc-slide]').textContent === '1 of 3'")
        _until(page, f"({c}.deckAnchors || {{}}).slide === 1")
        assert page.js("return window.HaskapCall.stats().pictures") == before + 2

        # Dark theme at a phone's width: the pictures are drawn again in the dark theme (once),
        # the slide fits, and the circle is still on the gitleaks step.
        page.js(MARK)
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        page.size(390, 844)
        _until(page, f"window.HaskapCall.stats().pictures === {before + 4:d}", 30000)
        _until(page, f"({c}.deckAnchors || {{}}).slide === 1 && ({c}.deckAnchors.pics || []).some(p => p.form === 'card')", 30000)
        page.js(MARK)
        page.js(f"{c}.scheduleRelayout(0); return 1")
        page.js(SETTLED, timeout=30)
        fit = page.js("const d = document.querySelector('[data-part=vc-deck]').getBoundingClientRect();"
                      " return [document.documentElement.scrollWidth, d.right, d.width]")
        assert fit[0] <= 390 and fit[1] <= 390, fit
        # (The deck's frame measures its slide again in its own time; the ink follows it.)
        for _ in range(40):
            on_card = page.js(where % ("card", "card", "gitleaks"))
            ell = next(e for e in page.js(INK.format(key=f"deck:{deck}:1")) if e[0] == "ellipse")
            if _around(ell, on_card, 2):
                break
            page.js("await new Promise(r => setTimeout(r, 250)); return 1")
        assert _around(ell, on_card, 2), (ell, on_card)
        _shot(page, "stage-deck-card-phone-dark")
        page.size(1280, 900)
        page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")
        _until(page, f"({c}.deckAnchors || {{}}).pics && {c}.deckAnchors.pics.length > 0", 20000)
        made = page.js("return window.HaskapCall.stats()")
        assert made["pictures"] == before + 4, made          # the light ones were kept
        assert max(made["pictureMs"]) < 5000, made

        # The frames load only their own files from this server: nothing else, and no request of
        # the page's own API (they are given what they show).
        base = auth.base.rstrip("/")
        framed = [r for r in page.requests if "/stage-frame/" in r["doc"]]
        assert any(r["url"].endswith("/stage-frame/lib/reveal/dist/reveal.js") for r in framed), framed
        bad = [r["url"] for r in framed if not (r["url"].startswith(base + "/stage-frame/")
                                                or r["url"].startswith(("data:", "blob:")))]
        assert not bad, bad
        # And they cannot reach the page (an opaque origin).
        assert page.js("try { document.querySelector('[data-part=vc-deck]').contentWindow.document; return 'reached'; }"
                       " catch (e) { return 'kept out'; }") == "kept out"
        assert page.js("return document.querySelector('[data-part=vc-deck]').getAttribute('sandbox')") == "allow-scripts"

        # A change's card as a slide's picture (page/entry_run.js erDiffFile): its file's head and
        # each row by its line number (the new one, else the old), top to bottom.
        ch = page.js("""const f = {path: 'app.py', status: 'changed', added: 2, removed: 1, hunks: [{header: '@@ -1,4 +1,5 @@',
            lines: [['ctx', 1, 1, 'def greet():'], ['del', 2, null, "    return 'hello'"], ['add', null, 2, "    return 'hello, world'"],
                    ['add', null, 3, ''], ['ctx', 3, 4, 'def main():']]}]};
          const box = document.createElement('div'); box.append(erDiffFile(f));
          const p = await window.HaskapCall.cardPicture(box, 'change');
          return p && {type: p.png.type, w: p.w, h: p.h, lines: p.regions.lines.map(l => [l[0], l[1], l[3]]), file: Object.keys(p.regions.file)};""")
        assert ch and ch["type"] == "image/png" and ch["w"] == 760 and ch["file"] == ["app.py"], ch
        assert [x[1] for x in ch["lines"]] == [1, 2, 2, 3, 4] and {x[0] for x in ch["lines"]} == {"app.py"}, ch
        ys = [x[2] for x in ch["lines"]]
        assert ys == sorted(ys) and ys[-1] < ch["h"], ch
        assert not page.errors, page.errors
    finally:
        page.close()


def test_the_deck_frame_cleans_the_graph_it_shows(tmp_path):
    # The deck frame's own cleaning (deck.js cleanSvg), run on an SVG with a script, event
    # handlers, links and references outside it: only the drawing is kept.
    src = (FRAME / "deck.js").read_text(encoding="utf-8")
    body = src[src.index("  const SVGNS"):src.index("  // Returns: this frame's own address")]
    page = browser.Page(tmp_path / "profile", width=800, height=600)
    try:
        page.goto("about:blank")
        time.sleep(0.3)
        bad = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
               'onload="alert(1)" width="10" height="10"><script>alert(2)</script>'
               '<style>@import url(https://x.example/a.css); .a{fill:url(https://x.example/p)}'
               ' .b{fill:url(#ok)} @font-face{src:url(data:font/woff2;base64,AAAA)}</style>'
               '<a href="https://x.example"><rect width="5" height="5"/></a>'
               '<image href="https://x.example/i.png" width="5" height="5"/>'
               '<foreignObject><div xmlns="http://www.w3.org/1999/xhtml">x</div></foreignObject>'
               '<use href="https://x.example/s.svg#a"/><use href="#ok"/>'
               '<g class="g-node" data-node="grp:s2" onclick="alert(3)" style="fill:url(https://x.example/f)">'
               '<rect id="ok" width="4" height="4" fill="url(#ok)"/><text>gitleaks</text></g>'
               '<animate attributeName="href" to="javascript:alert(4)"/></svg>')
        out = page.js(body + f" return cleanSvg({bad!r});")
        assert out and out.startswith("<svg") and "gitleaks" in out, out
        for gone in ("onload", "onclick", "<script", "x.example", "foreignObject", "<image",
                     "<a ", "animate", "javascript:", "@import"):
            assert gone not in out, (gone, out)
        assert 'data-node="grp:s2"' in out and 'href="#ok"' in out and "url(#ok)" in out
        assert "data:font/woff2;base64,AAAA" in out
        assert page.js(body + " return cleanSvg('<html><body>no</body></html>');") == ""
        assert not re.search(r"\bon\w+=", out)
    finally:
        page.close()
