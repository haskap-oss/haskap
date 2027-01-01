# tests/voice/test_voice_call_ui.py
# Purpose: Checks the voice call in the real page in headless Chrome: started from the composer's voice controls in a conversation with Haskap, and from a fresh chat (the call makes the conversation, opens it, and the first thing said is its title and Haskap's first turn); Gallery with Haskap's logo and initials; the speaker's ring, sound bars and named captions; talking over Haskap stops it at once with the pill; "invite the Reviewer" adds its tile with its own voice; what Haskap shares fills the stage (Sharing) and is a card in the chat panel, where everything spoken is marked with its voice; an action Haskap asks for waits for Approve, which takes typed chat's Start route; the theme's tokens in light, dark and a preset theme; a phone's width; Leave keeps the conversation.
# Used by: pytest (scripts/run_tests.py collects it). Run on its own (one browser file at a time).
#
# The real server with the owner signed in; Chrome's fake microphone. Stand-ins: the speech
# engine (a tone per sentence; the test says when the person talks and what they said) and the
# members' host sessions (tests.haskap_agents' opener: the real planner and groupchat, the real
# MCP tools). Nothing loads a model. HASKAP_VOICE_SHOTS=<folder> keeps screenshots.

from __future__ import annotations

import array
import math
import os
import queue
import threading
from pathlib import Path

import pytest

from harness.haskap_agents import groupchat, planner
from harness.voice import call, call_route, speakable
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener
from tests.support import browser, owner_auth_world, signin

auth = owner_auth_world.auth
SHOTS = Path(os.environ.get("HASKAP_VOICE_SHOTS") or "")
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]


# A tone of seconds at 16 kHz (what each sentence "says").
def _tone(seconds: float) -> bytes:
    n = int(16000 * seconds)
    return array.array("h", (int(6000 * math.sin(2 * math.pi * 330 * i / 16000))
                             for i in range(n))).tobytes()


class Engine:
    def __init__(self):
        self.talking = threading.Event()
        self.segments: queue.Queue = queue.Queue()
        self.said: list[str] = []
        self.seconds = 1.6                        # how long each sentence sounds

    def say(self, text, v, cancel):
        for shown, _ in speakable.prepare(text):
            if cancel.is_set():
                return
            self.said.append(v.id)
            yield shown, 16000, _tone(self.seconds)

    def hear(self, pcm):
        try:
            seg = self.segments.get_nowait()
        except queue.Empty:
            seg = None
        return {"speech": self.talking.is_set(), "segments": [seg] if seg else []}

    def transcribe(self, pcm):
        return pcm.decode()

    def reset(self):
        pass

    def close(self):
        pass


# The stand-ins every call here uses; scripts are the host sessions' turns (opener's).
# Returns: {"engine", "started", "made", "opener"}.
def _stand_ins(monkeypatch, *scripts) -> dict:
    from harness.ui import plan_runs

    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    monkeypatch.setattr(call_route, "ready", lambda download=False: None)
    from harness.voice import choices, speech

    # Speech recognition is the stand-in engine's, so the call button need not wait for a
    # speech model ("Getting voice ready…", harness.voice.choices.readiness).
    monkeypatch.setattr(choices, "readiness", lambda: {"state": "ready", "model": "stand-in",
                                                       "detail": "Voice: ready.", "settings": ""})
    monkeypatch.setattr(speech, "sample", lambda v: (16000, _tone(0.5)))
    # (The stage's drawing and slide tools are not installed here: nothing is downloaded.)
    from harness.voice import stage

    monkeypatch.setattr(stage, "start_install", stage.state)
    eng = Engine()
    monkeypatch.setattr(call, "make_engine", lambda: eng)
    started = []
    monkeypatch.setattr(plan_runs, "start", lambda state, cid, body: (
        started.append((cid, body)) or (202, {"run_id": "run-call-1"})))
    # Haskap has its model here (Agents & workflows), so a fresh chat's first message, and its
    # call, go on CLAUDE (GET /api/planner's "catalog").
    from harness.ui import server

    options = server.UIState._planner_options
    route, model = CLAUDE.split("/", 1)
    monkeypatch.setattr(server.UIState, "_planner_options", lambda self: {
        **options(self), "selected": {"route": route, "model": model, "name": "Haiku 5.5",
                                      "route_name": "Claude", "route_kind": "subscription"}})
    # GitHub is connected and a repository chosen (stand-ins; nothing reaches GitHub): the start
    # page's composer is not locked.
    monkeypatch.setattr(server.UIState, "target_chosen", lambda self: True)
    monkeypatch.setattr(server.UIState, "github_status", lambda self: {
        "connected": True, "login": "octo", "source": "token", "can_disconnect": True})
    op, made = opener(*scripts)
    agents = call.Agents
    monkeypatch.setattr(call, "Agents", lambda: agents(opener=op))
    return {"engine": eng, "started": started, "made": made, "opener": op}


def _end_calls() -> None:
    for c in list(call.CALLS.values()):
        c.ended = True
    call.CALLS.clear()


@pytest.fixture
def world(monkeypatch):
    got = _stand_ins(
        monkeypatch,
        [[("call", "propose_task", TASK), ("text", "Proposed.")]],
        # Haskap on the call: shares the plan while it explains it; later replies to the guest.
        [[("call", "share_on_stage", {"what": "plan"}),
          ("text", ("Here is the plan. It has two steps. Superpowers builds the fix. "
                    "Gitleaks checks it for secrets."))],
         [("call", "ask_person", {"action": "start_run", "why": "The Reviewer agrees."}),
          ("text", "Good point. Shall I start the run?")]],
        # The Reviewer, invited by the person's words: it only speaks.
        [[("names",), ("call", "give_verdict", {"verdict": "agree", "summary": "Fine."}),
          ("text", "The plan looks sound to me.")]])
    v = planner.start("Fix my login bug", CLAUDE, opener=got["opener"])
    yield {**got, "cid": v["id"]}
    _end_calls()


# A call from a fresh chat: nothing is in place before it; Haskap's one session answers the
# first thing said.
@pytest.fixture
def fresh(monkeypatch):
    yield _stand_ins(monkeypatch, [[("text", "Happy to. Where shall it be?")]])
    _end_calls()


def _until(page, cond: str, ms: int = 20000):
    return page.js(f"await until(() => {cond}, {ms}); return {cond}", timeout=ms / 1000 + 30)


def _shot(page, name: str) -> None:
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.shot(SHOTS / f"call-{name}.png")


# The id of the Start button of the stage's plan card, and what in that card (its graph apart) has an
# id that is on the page twice, or is described by an element that is not there.
OWN_IDS = """
  const card = document.querySelector('.vc-shown [data-part=plan-card]'), wrong = [];
  for (const e of card.querySelectorAll('[id]')) if (document.querySelectorAll('[id="' + CSS.escape(e.id) + '"]').length > 1) wrong.push(e.id);
  for (const k of ['aria-labelledby', 'aria-describedby']) for (const e of [card, ...card.querySelectorAll('[' + k + ']')])
    for (const id of (e.getAttribute(k) || '').split(' ').filter(Boolean)) if (!document.getElementById(id)) wrong.push(k + ' ' + id);
  return [card.querySelector('[data-part=plan-start]').id, wrong];"""


# Every token the call reads, as the page's theme sets it, against what the call draws.
THEMED = """
  const probe = document.createElement('div'); document.body.append(probe);
  const css = v => { probe.style.background = 'var(' + v + ')'; return getComputedStyle(probe).backgroundColor; };
  const want = {bg: css('--bg'), panel: css('--panel'), raised: css('--raised')};
  probe.remove();
  const call = document.querySelector('.vcall'), stage = call.querySelector('.vc-stage');
  const tile = call.querySelector('.vc-tile'), bar = call.querySelector('.vc-ctrl');
  return {want, got: {bg: getComputedStyle(call).backgroundColor, panel: getComputedStyle(stage).backgroundColor,
          raised: getComputedStyle(tile).backgroundColor, bar: getComputedStyle(bar).backgroundColor},
          ink: getComputedStyle(call).color};"""


def _themed(page) -> dict:
    got = page.js("await new Promise(r => setTimeout(r, 250));" + THEMED)
    assert got["got"]["bg"] == got["want"]["bg"], got
    assert got["got"]["panel"] == got["want"]["panel"], got
    assert got["got"]["raised"] == got["want"]["raised"] == got["got"]["bar"], got
    return got


def test_a_voice_call_in_a_conversation(auth, world, tmp_path, acting_on):
    cid, eng = world["cid"], world["engine"]
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=900, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required"))
    try:
        signin.open_signed_in(page, auth.base, session=session)
        # On the start page the voice controls have the call too (it starts a conversation).
        page.js("await until(() => document.getElementById('send') && document.getElementById("
                "'send').dataset.mode === 'voice' && !!plannerOpts, 30000); return 1", timeout=60)
        page.click("#send")
        _until(page, "!!document.querySelector('[data-voice-btn=end]')")
        assert page.js("return [...document.querySelectorAll('[data-voice-btn]')].map(b => "
                       "b.dataset.voiceBtn)") == ["mute", "call", "end"]
        page.click("[data-voice-btn=end]")
        page.js(f"location.hash = '#planner/{cid}'; await until(() => document.querySelector("
                "'[data-part=agent-conversation]') && document.getElementById('send')"
                ".dataset.mode === 'voice', 30000); return 1", timeout=60)
        # The composer's voice control: dictation as before, and a call beside it.
        page.click("#send")
        _until(page, "!!document.querySelector('[data-voice-btn=call]')")
        assert page.js("return [...document.querySelectorAll('[data-voice-btn]')].map(b => "
                       "b.dataset.voiceBtn)") == ["mute", "call", "end"]
        page.click("[data-voice-btn=call]")
        _until(page, "document.querySelectorAll('.vcall .vc-tile').length === 2")
        assert not page.js("return !!document.querySelector('[data-voice-btn]')")
        # Gallery: Haskap's tile has the logo, the person's their initial; the top bar.
        tiles = page.js("return [...document.querySelectorAll('.vc-tile')].map(t => [t.dataset.member,"
                        " !!t.querySelector('.vc-av .mark'), t.querySelector('.vc-av').textContent,"
                        " t.querySelector('.vc-name').textContent])")
        assert tiles == [["haskap", True, "", "Haskap· Nora"], ["you", False, "Y", "You"]]
        assert page.js("return document.querySelector('[data-part=vc-count]').textContent") == \
            "2 on the call"
        assert page.js("return [...document.querySelectorAll('.vc-ctrl button')].map(b => "
                       "b.getAttribute('aria-label') || b.textContent)") == [
            "Mute", "Captions", "Shared", "People", "Chat", "Invite", "Leave"]
        _themed(page)
        _shot(page, "gallery")

        # The person speaks: Haskap answers aloud, shares the plan (Sharing) as it does.
        # (Long sentences: it is still speaking when the person talks over it, also on a busy computer.)
        eng.seconds = 12.0
        eng.segments.put(b"Tell me the plan.")
        _until(page, "!!document.querySelector('.vc-share[data-kind=plan]')", 30000)
        _until(page, "!!document.querySelector('.vc-tile.speaking[data-member=haskap] .vc-bars')", 30000)
        assert page.js("return document.querySelector('.vc-cap b').textContent") == "Haskap"
        # Its clip is decoded and playing (WebAudio), not skipped.
        _until(page, "!!(window.HaskapCall.current().playing && window.HaskapCall.current().playing.node)")
        # The stage draws the chat's own Proposed plan card, its buttons working as in the chat
        # (its copy's ids its own: the chat's card keeps #plan-start).
        _until(page, "!!document.querySelector('.vc-shown [data-part=plan-card] [data-part=plan-start]')", 20000)
        assert page.js("return document.querySelector('.vc-shown').inert") is False
        assert page.js(OWN_IDS) == ["plan-start-stage", []]
        # Also after it is drawn again (as a press on it does).
        page.js("document.querySelector('.vc-shown [data-part=plan-start]').dataset.was = '1';"
                " await hostPlanRefill(view, document.querySelector('.vc-shown [data-part=plan-card]'),"
                " {say: () => {}, scope: 'stage'}); return 1")
        assert page.js("return !document.querySelector('.vc-shown [data-part=plan-start]').dataset.was")
        assert page.js(OWN_IDS) == ["plan-start-stage", []]
        assert page.js("return !!document.querySelector('.vc-strip .vc-tile')")
        _shot(page, "sharing")
        # Talking over Haskap: it stops at once, and the pill says why.
        eng.talking.set()
        _until(page, "/You started talking/.test(document.querySelector('[data-part=vc-pill] span')"
                     ".textContent)", 10000)
        _until(page, "!document.querySelector('.vc-tile.speaking[data-member=haskap]')", 3000)
        eng.talking.clear()
        eng.seconds = 1.6
        assert page.js("return document.querySelector('[data-part=vc-pill] span').textContent") == \
            "You started talking, so Haskap stopped"
        assert len(eng.said) < 4                  # the rest of its reply was not made
        _shot(page, "stopped")

        # "Invite the Reviewer": its tile, with a voice of its own. It only speaks: no stage tools.
        eng.segments.put(b"Invite the Reviewer.")
        _until(page, "!!document.querySelector('.vc-tile[data-member=reviewer]')", 30000)
        # Its tile has its mark as the chat has it: its color as the ring (page/agent_marks.js).
        ring = page.js("return await until(() => document.querySelector('.vc-tile[data-member=reviewer] .vc-av').style.getPropertyValue('--agent-color'), 15000)")
        assert ring.startswith(("var(--ac-", "color-mix(")), ring
        # Then Haskap asks to start the run.
        _until(page, "!!document.querySelector('[data-part=vc-requests] [data-vc=approve]')", 30000)
        voices = page.js("return [...document.querySelectorAll('.vc-strip .vc-tile .vc-name .v')]"
                         ".map(v => v.textContent)")
        assert len(voices) == 2 and len(set(voices)) == 2, voices
        assert world["started"] == []             # nothing starts before Approve
        _shot(page, "request")
        page.click("[data-part=vc-requests] [data-vc=approve]")
        _until(page, "!document.querySelector('[data-part=vc-requests]')", 15000)
        assert world["started"] == [(cid, {"task_version": 1, "workflow": "plan",
                                           "request_id": world["started"][0][1]["request_id"]})]
        # Approving shows nothing by itself: Haskap shows what it chooses.
        assert page.js("return window.HaskapCall.current().view.stage.kind") == "plan"
        # A tap on the stage opens the item in the chat; the call goes on, small, in the corner.
        page.click("[data-part=vc-canvas]")
        _until(page, "document.querySelector('.vcall').hidden && !!document.querySelector('[data-part=vc-mini]')")
        assert page.js("return !!document.getElementById('plan-card')")
        _shot(page, "in-chat")
        page.click("[data-part=vc-mini] [data-vc=back]")
        _until(page, "!document.querySelector('.vcall').hidden && !document.querySelector('[data-part=vc-mini]')")
        # Stop showing: the blank board is left.
        page.click("[data-vc=stop-share]")
        _until(page, "!!document.querySelector('[data-part=vc-board]')", 10000)

        # The chat panel: what was said, marked spoken with its voice; the shared plan as a card.
        page.click("[data-vc=chat]")
        _until(page, "/Shared: the plan/.test(document.querySelector('[data-part=vc-chat]').innerText)")
        # (A line said beside a turn that runs is written once that turn has ended.)
        _until(page, "/You stopped Haskap's share/.test(document.querySelector('[data-part=vc-chat]').innerText)", 30000)
        text = page.js("return document.querySelector('[data-part=vc-chat]').innerText")
        assert "spoken · Nora" in text and "Tell me the plan." in text, text
        assert "The plan looks sound to me." in text
        assert "You stopped Haskap's share" in text
        # Typing during the call is answered on the call.
        page.js("const i = document.querySelector('[data-part=vc-type]'); i.value = 'Thanks!';"
                " i.form.requestSubmit(); return 1")
        _shot(page, "chat")
        # People, with the disclosure to invite (an SVG chevron, not a triangle).
        page.click("[data-vc=people]")
        _until(page, "!!document.querySelector('[data-part=vc-invite] summary svg.vc-chev')")
        assert page.js("await new Promise(r => setTimeout(r, 600)); return document."
                       "querySelectorAll('[data-part=vc-invite]').length") == 1

        # The theme's tokens: dark, and a preset theme the way Appearance sets it.
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        dark = _themed(page)
        _shot(page, "dark")
        page.js("document.documentElement.setAttribute('data-theme', 'light'); return 1")
        light = _themed(page)
        assert dark["got"]["bg"] != light["got"]["bg"] and dark["ink"] != light["ink"]
        page.js("const s = document.documentElement.style; s.setProperty('--bg', '#11151B');"
                " s.setProperty('--panel', '#1C2430'); s.setProperty('--ink', '#EDF1F7'); return 1")
        preset = _themed(page)
        assert preset["got"]["bg"] == "rgb(17, 21, 27)"
        page.js("const s = document.documentElement.style; ['--bg','--panel','--ink'].forEach(v =>"
                " s.removeProperty(v)); return 1")

        # A phone's width: nothing scrolls sideways, every control is on screen.
        page.size(390, 844)
        page.click("[data-vc=people]")             # the panel closes
        fit = page.js("await new Promise(r => setTimeout(r, 300)); return [document.documentElement"
                      ".scrollWidth, Math.max(...[...document.querySelectorAll('.vc-ctrl button')]"
                      ".map(b => b.getBoundingClientRect().right))]")
        assert fit[0] <= 390 and fit[1] <= 390, fit
        _shot(page, "phone")
        page.size(1440, 900)

        # Leave: the call ends, the conversation goes on as chat.
        page.click("[data-vc=leave]")
        _until(page, "!document.querySelector('.vcall')")
        _until(page, "/Voice call ended/.test(document.querySelector('[data-part=np-messages]')"
                     ".innerText)", 20000)
        assert call.get(cid) is None
        text = page.js("return document.querySelector('[data-part=np-messages]').innerText")
        assert "spoken · Nora" in text and "Here is the plan." in text
        assert page.js("return !!document.querySelector('[data-part=np-shared]')")

        # Haskap's voice for Settings' Voice card: the voices, saved on change, and Listen.
        page.js("document.body.append(window.HaskapCall.haskapVoiceRow()); await until(() =>"
                " document.querySelectorAll('[data-part=haskap-voice] option').length > 5); return 1")
        assert page.js("return document.querySelector('[data-part=haskap-voice] select').value") == "nora"
        page.js("const s = document.querySelector('[data-part=haskap-voice] select'); s.value = 'owen';"
                " s.dispatchEvent(new Event('change')); await until(() => /Owen/.test(document."
                "querySelector('.vc-voice-said').textContent)); return 1")
        from harness.voice import speech

        assert speech.haskap_choice() == {"source": "local", "voice": "owen"}
        page.click("[data-part=haskap-voice-listen]")
        _until(page, "!document.querySelector('[data-part=haskap-voice-listen]').disabled")
        assert page.js("return document.querySelector('.vc-voice-said').textContent") == ""
        assert not page.errors, page.errors
    finally:
        page.close()


# Returns: The conversation cid's view once cond(view) holds (polled up to seconds).
def _view_until(cid: str, cond, seconds: float = 30.0) -> dict:
    import time

    end = time.monotonic() + seconds
    while True:
        v = planner.get(cid)
        if cond(v) or time.monotonic() > end:
            return v
        time.sleep(0.1)


def test_a_voice_call_from_a_fresh_chat(auth, fresh, tmp_path):
    eng = fresh["engine"]
    before = {r["id"] for r in planner.listing()}
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=900, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required"))
    try:
        signin.open_signed_in(page, auth.base, session=session)
        page.js("await until(() => document.getElementById('send') && document.getElementById("
                "'send').dataset.mode === 'voice' && !!plannerOpts, 30000); return 1", timeout=60)
        # The start page's voice controls: the phone between Mute and End.
        page.click("#send")
        _until(page, "!!document.querySelector('[data-voice-btn=call]')")
        assert page.js("return [...document.querySelectorAll('[data-voice-btn]')].map(b => "
                       "b.dataset.voiceBtn)") == ["mute", "call", "end"]
        assert page.js("return location.hash") in ("", "#")
        # Pressed: a conversation is made, opened, and the call starts in it.
        page.click("[data-voice-btn=call]")
        _until(page, "document.querySelectorAll('.vcall .vc-tile').length === 2")
        cid = page.js("return view.id")
        assert cid.startswith("planner-") and cid not in before
        assert page.js("return location.hash") == f"#planner/{cid}"
        assert page.js("return window.HaskapCall.current().cid") == cid
        assert page.js("return document.querySelector('.vc-title').textContent") == "Voice call"
        # Listed like any other, as "Voice call" until something is said; no message of the
        # person's was made up: the call's own line is the first.
        made = [r for r in planner.listing() if r["id"] not in before]
        assert [(r["id"], r["title"]) for r in made] == [(cid, "Voice call")]
        _until(page, f"!!document.querySelector('[data-part=side-row][data-id=\"{cid}\"]')")
        v = planner.get(cid)
        assert [(m["who"], m["text"]) for m in v["messages"]] == [("system", "Voice call started")]
        assert v["connection"] == CLAUDE and v["request"] == ""

        # The first thing said is its title, and Haskap's first turn on it.
        eng.segments.put(b"Plan a picnic for Saturday.")
        v = _view_until(cid, lambda v: any(m["who"] == "planner" for m in v["messages"]))
        assert [m["who"] for m in v["messages"]] == ["system", "person", "planner"], v["messages"]
        assert v["messages"][1]["text"] == "Plan a picnic for Saturday."
        assert v["messages"][1].get("spoken") is True
        assert v["request"] == "Plan a picnic for Saturday."
        first = fresh["made"][0].texts[0]
        assert "The person's request (spoken (transcribed)):\nPlan a picnic for Saturday." in first
        assert [r["title"] for r in planner.listing() if r["id"] == cid] == [
            "Plan a picnic for Saturday."]
        _until(page, "/Plan a picnic/.test(document.querySelector('.vc-title').textContent)")
        _until(page, f"/Plan a picnic/.test(document.querySelector('[data-part=side-row][data-id=\"{cid}\"]')"
                     ".textContent)", 30000)

        page.click("[data-vc=leave]")
        _until(page, "!document.querySelector('.vcall')")
        assert call.get(cid) is None
        assert not page.errors, page.errors
    finally:
        page.close()


# The first call, with the voices not here yet: the call asks with their size and downloads nothing
# before the yes; Not now closes it; a failed download says why and offers to try again; then the
# progress shows, and the call starts by itself.
def test_the_first_call_asks_before_it_downloads(auth, world, tmp_path, monkeypatch):
    from harness.voice import call_route

    cid, mb = world["cid"], 1048576
    now = {"state": "not_installed", "done": 0, "total": 238 * mb, "detail": "Not here yet."}
    yes = []

    def ready(download=False):
        if download:
            yes.append(1)
            now.update(state="failed" if len(yes) == 1 else "installing", done=60 * mb,
                       detail="It could not be downloaded.")
        if now["state"] == "ready":
            return None
        if now["state"] == "installing":
            return 202, {"speech": dict(now)}
        return 409, {"kind": "voices_needed", "error": now["detail"], "speech": dict(now)}

    monkeypatch.setattr(call_route, "ready", ready)
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1280, height=820, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required"))
    asked = "document.querySelector('.vcall [data-part=vc-download]')"
    begin = f"window.HaskapCall.start('{cid}'); return 1"
    try:
        signin.open_signed_in(page, auth.base, session=session)
        page.js(f"location.hash = '#planner/{cid}'; await until(() => document.querySelector("
                "'[data-part=agent-conversation]'), 30000); await until(() => window.HaskapCall,"
                " 30000); return 1", timeout=60)
        page.js(begin)
        _until(page, f"!!{asked}")
        text = page.js(f"return {asked}.innerText")
        assert "238 MB" in text and "once" in text and "Download and start" in text, text
        assert yes == []
        _shot(page, "first-ask-light")
        page.click("[data-part=vc-download-no]")
        _until(page, "!document.querySelector('.vcall')")
        assert yes == [], "Not now downloads nothing"
        page.js(begin)
        _until(page, f"!!{asked}")
        page.click("[data-part=vc-download-yes]")
        _until(page, f"{asked} && {asked}.innerText.includes('Try again')")
        assert "It could not be downloaded." in page.js(f"return {asked}.innerText")
        page.js("document.documentElement.setAttribute('data-theme', 'dark'); return 1")
        _shot(page, "first-failed-dark")
        page.click("[data-part=vc-download-yes]")
        _until(page, "!!document.querySelector('[data-part=vc-waiting] progress')")
        assert "60 of 238 MB" in page.js(
            "return document.querySelector('[data-part=vc-waiting]').innerText")
        _shot(page, "first-installing-dark")
        now["state"] = "ready"
        _until(page, "document.querySelectorAll('.vcall .vc-tile').length === 2")
        assert len(yes) == 2 and not page.errors, page.errors
    finally:
        page.close()
