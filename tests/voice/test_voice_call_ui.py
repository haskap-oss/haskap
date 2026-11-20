# tests/voice/test_voice_call_ui.py
# Purpose: Checks the voice call in the real page in headless Chrome: started from the composer's voice controls in a conversation with Haskap; Gallery with Haskap's logo and initials; the speaker's ring, sound bars and named captions; talking over Haskap stops it at once with the pill; "invite the Reviewer" adds its tile with its own voice; what Haskap shares fills the stage (Sharing) and is a card in the chat panel, where everything spoken is marked with its voice; an action Haskap asks for waits for Approve, which takes typed chat's Start route; the theme's tokens in light, dark and a preset theme; a phone's width; Leave keeps the conversation.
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

    def say(self, text, v, cancel):
        for shown, _ in speakable.prepare(text):
            if cancel.is_set():
                return
            self.said.append(v.id)
            yield shown, 16000, _tone(1.6)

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


@pytest.fixture
def world(monkeypatch):
    from harness.ui import plan_runs

    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    monkeypatch.setattr(call_route, "ready", lambda: None)
    from harness.voice import speech

    monkeypatch.setattr(speech, "sample", lambda v: (16000, _tone(0.5)))
    eng = Engine()
    monkeypatch.setattr(call, "make_engine", lambda: eng)
    started = []
    monkeypatch.setattr(plan_runs, "start", lambda state, cid, body: (
        started.append((cid, body)) or (202, {"run_id": "run-call-1"})))
    op, _made = opener(
        [[("call", "propose_task", TASK), ("text", "Proposed.")]],
        # Haskap on the call: shares the plan while it explains it; later replies to the guest.
        [[("call", "share_on_stage", {"what": "plan", "point_at": "gitleaks"}),
          ("text", ("Here is the plan. It has two steps. Superpowers builds the fix. "
                    "Gitleaks checks it for secrets."))],
         [("call", "ask_person", {"action": "start_run", "why": "The Reviewer agrees."}),
          ("text", "Good point. Shall I start the run?")]],
        # The Reviewer, invited by the person's words.
        [[("call", "share_on_stage", {"what": "options"}),
          ("call", "give_verdict", {"verdict": "agree", "summary": "Fine."}),
          ("text", "The plan looks sound to me.")]])
    agents = call.Agents
    monkeypatch.setattr(call, "Agents", lambda: agents(opener=op))
    v = planner.start("Fix my login bug", CLAUDE, opener=op)
    yield {"cid": v["id"], "engine": eng, "started": started}
    for c in list(call.CALLS.values()):
        c.ended = True
    call.CALLS.clear()


def _until(page, cond: str, ms: int = 20000):
    return page.js(f"await until(() => {cond}, {ms}); return {cond}", timeout=ms / 1000 + 30)


def _shot(page, name: str) -> None:
    if SHOTS.name:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.shot(SHOTS / f"call-{name}.png")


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


def test_a_voice_call_in_a_conversation(auth, world, tmp_path):
    cid, eng = world["cid"], world["engine"]
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=900, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required"))
    try:
        signin.open_signed_in(page, auth.base, session=session)
        # Outside a conversation the voice control is plain dictation, as before: no call.
        page.js("await until(() => document.getElementById('send') && document.getElementById("
                "'send').dataset.mode === 'voice', 30000); return 1", timeout=60)
        page.click("#send")
        _until(page, "!!document.querySelector('[data-voice-btn=end]')")
        assert page.js("return [...document.querySelectorAll('[data-voice-btn]')].map(b => "
                       "b.dataset.voiceBtn)") == ["mute", "end"]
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
        eng.segments.put(b"Tell me the plan.")
        _until(page, "!!document.querySelector('.vc-share[data-kind=plan]')", 30000)
        _until(page, "!!document.querySelector('.vc-tile.speaking[data-member=haskap] .vc-bars')", 30000)
        assert page.js("return document.querySelector('.vc-cap b').textContent") == "Haskap"
        # Its clip is decoded and playing (WebAudio), not skipped.
        _until(page, "!!(window.HaskapCall.current().playing && window.HaskapCall.current().playing.node)")
        # The stage draws the chat's own Proposed plan card, to look at only (inert).
        _until(page, "!!document.querySelector('.vc-shown [data-part=plan-card]')", 20000)
        assert page.js("return document.querySelector('.vc-shown').inert") is True
        assert page.js("return document.querySelector('[data-part=vc-pointer]').textContent") == \
            "● Haskap is pointing at gitleaks"
        assert page.js("return !!document.querySelector('.vc-strip .vc-tile')")
        _shot(page, "sharing")
        # Talking over Haskap: it stops at once, and the pill says why.
        eng.talking.set()
        _until(page, "/You started talking/.test(document.querySelector('[data-part=vc-pill] span')"
                     ".textContent)", 10000)
        _until(page, "!document.querySelector('.vc-tile.speaking[data-member=haskap]')", 3000)
        eng.talking.clear()
        assert page.js("return document.querySelector('[data-part=vc-pill] span').textContent") == \
            "You started talking, so Haskap stopped"
        assert len(eng.said) < 4                  # the rest of its reply was not made
        _shot(page, "stopped")

        # A guest's share needs approval: "Ask me" (People, who approves a share).
        page.click("[data-vc=people]")
        _until(page, "!!document.querySelector('[data-part=vc-policy] select')")
        page.js("const s = document.querySelector('[data-part=vc-policy] select'); s.value = 'ask';"
                " s.dispatchEvent(new Event('change')); return 1")
        _until(page, "window.HaskapCall.current().view.policy === 'ask'")
        page.click("[data-vc=people]")
        # "Invite the Reviewer": its tile, with a voice of its own. It raises its hand to show
        # the options: the badge on its tile, answered there.
        eng.segments.put(b"Invite the Reviewer.")
        _until(page, "!!document.querySelector('.vc-tile[data-member=reviewer]')", 30000)
        _until(page, "!!document.querySelector('.vc-tile[data-member=reviewer] [data-part=vc-hand]')", 30000)
        assert page.js("return document.querySelector('[data-part=vc-hand] .vc-hand-words')"
                       ".textContent") == "wants to show: the options"
        _shot(page, "hand")
        page.click(".vc-tile[data-member=reviewer] [data-vc=hand-approve]")
        # Haskap's plan is on the stage: the Reviewer's share waits its turn.
        _until(page, "/Next: Reviewer, the options/.test((document.querySelector('[data-part=vc-next]')"
                     " || {}).textContent || '')", 15000)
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
        # The run's progress is on the stage (the person's); stopping it brings the next share.
        _until(page, "!!document.querySelector('.vc-share[data-kind=run]')", 15000)
        page.click("[data-vc=stop-share]")
        _until(page, "!!document.querySelector('.vc-share[data-kind=options] .vc-shown [data-part=plan-card]')", 20000)
        # A tap on the stage opens the item in the chat; the call goes on, small, in the corner.
        page.click("[data-part=vc-canvas]")
        _until(page, "document.querySelector('.vcall').hidden && !!document.querySelector('[data-part=vc-mini]')")
        assert page.js("return !!document.getElementById('plan-card')")
        _shot(page, "in-chat")
        page.click("[data-part=vc-mini] [data-vc=back]")
        _until(page, "!document.querySelector('.vcall').hidden && !document.querySelector('[data-part=vc-mini]')")

        # The chat panel: what was said, marked spoken with its voice; the shared plan as a card.
        page.click("[data-vc=chat]")
        _until(page, "/Shared: the plan/.test(document.querySelector('[data-part=vc-chat]').innerText)")
        text = page.js("return document.querySelector('[data-part=vc-chat]').innerText")
        assert "spoken · Nora" in text and "Tell me the plan." in text, text
        assert "The plan looks sound to me." in text
        assert "Reviewer raised a hand: wants to show the options" in text
        assert "You let Reviewer show the options" in text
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
