# tests/ui/test_call_actions_ui.py
# Purpose: What Haskap and its guests do in the workspace, shown during a voice call on the real
#   page (page/voice_call.js, page/new_planner.js npTimeline; harness.haskap_agents.activity,
#   harness.voice.call): the member's tile says the step running now under its name ("Searching
#   for “veil”", "Reading page/ambient_background.js", "Running the tests") in place of
#   "Thinking…", and goes back when the turn ends; "The tests failed" in the failed colour for a
#   few seconds, then the next step; "Waiting for you · <what>" in the warning colour, the tile's
#   border too, while the call's own Yes and No box waits (No answers it); "Speaking" stays the
#   tile's state with the step as a quieter second line; a guest's tile shows its own step; in
#   Sharing the strip's tiles keep the step, cut short. The call's Chat panel shows each turn's
#   Timeline, compact: "Working 0:16 · 4 actions" folded to the step running now, its chevron
#   opening the whole rail with the edit's diff; "Worked for 9 s · 5 actions" once done; the step
#   waiting for the person ("Waiting for your yes: ..."). The chat's own Timeline is unchanged.
#   Screenshots of each state, light and dark (HASKAP_TEST_SHOTS, call-actions).
# Used by: pytest browser runs, one file at a time. No model or provider is contacted: the turns'
#   steps are recorded straight into the conversation's activity (as Haskap's MCP server records
#   them) and the voice is tests/voice/test_voice_call_ui.py's stand-in engine.

from __future__ import annotations

import json
import time

from harness.haskap_agents import activity, groupchat
from tests.planning.test_team_tree_ui import world  # noqa: F401 - the fixture
from tests.support.browser import Page
from tests.support.shots import shots_folder
from tests.ui.test_group_chat_ui import (  # noqa: F401 - the fixture
    BOTH,
    _conv,
    _open,
    chat,
)
from tests.ui.test_model_picker import (  # noqa: F401 - fixtures, marks
    _media,
    pytestmark,
    six,
)

SHOTS = shots_folder("call-actions")
AMB = "harness/ui/page/ambient_background.js"
TESTS = ".venv/bin/python -m pytest -q tests/ui/test_background_frame.py"
OLD = "  }\n  // The veil a sealed frame's code is given.\n  const CODE_VEIL = 0.6;\n  // Paints the veil.\n"
NEW = "  }\n  // The veil a sealed frame's code is given.\n  const CODE_VEIL = 0.45;\n  // Paints the veil.\n"
FAIL = ["..F.                                                                     [100%]",
        "=================================== FAILURES ===================================",
        "!E       AssertionError: the sealed frame's veil is 0.45; the policy needs at least 0.6",
        "FAILED tests/ui/test_background_frame.py::test_the_frame_policy",
        "1 failed, 3 passed in 17.92s"]
DONE_TEXT = "I lowered the veil to 0.45. The background tests pass now."

TILE = """const t = document.querySelector('.vcall .vc-tile[data-member=%s]');
if (!t) return null;
const a = t.querySelector('[data-part=vc-action]'), mark = a && a.querySelector('.st-ic');
const st = getComputedStyle(t), probe = document.createElement('i');
probe.style.color = 'var(--st-warning)'; t.append(probe); const warn = getComputedStyle(probe).color; probe.remove();
return {act: a ? a.innerText.trim() : '', tone: a ? a.dataset.tone : '', pill: (t.querySelector('.vc-state') || {}).innerText || '',
  wait: t.classList.contains('wait'), speaking: t.classList.contains('speaking'), arcs: !!(a && a.querySelector('.ui-twin-mini')),
  mark: mark ? mark.dataset.st : '', label: t.getAttribute('aria-label'), border: st.borderTopColor, warn,
  color: a ? getComputedStyle(a).color : '', name: (t.querySelector('.vc-who') || t.querySelector('.vc-name')).innerText.trim(),
  side: document.documentElement.scrollWidth > innerWidth + 1}"""

PANEL = """const box = document.querySelector('.vcall [data-part=vc-chat]');
const tls = [...box.querySelectorAll('[data-part=np-timeline]')];
const tl = tls.find(x => x.dataset.turn === %s);
if (!tl) return null;
const head = tl.querySelector(':scope > [data-part=np-tl-head]');
const line = s => s.querySelector('.np-step-line').innerText.replace(/\\s+/g, ' ').trim();
return {compact: tl.hasAttribute('data-compact'), state: tl.dataset.state, head: head.innerText.replace(/\\s+/g, ' ').trim(),
  button: head.tagName === 'BUTTON', expanded: head.getAttribute('aria-expanded'),
  attn: [...tl.querySelectorAll(':scope > [data-part=np-tl-attention] > [data-part=np-step]')].map(s => s.dataset.state + ':' + line(s)),
  rail: [...tl.querySelectorAll(':scope > [data-part=np-rail] > li')].map(s => s.dataset.state + ':' + line(s)),
  bodies: tl.querySelectorAll('[data-part=np-step-body]').length,
  term: [...tl.querySelectorAll('[data-part=np-term-body]')].map(b => b.innerText).join('\\n'),
  diff: [...tl.querySelectorAll('[data-part=np-tl-diff] .er-diff-lines > div')].map(r => r.dataset.kind + ':' + r.querySelector('.t').innerText),
  chips: [...tl.querySelectorAll('[data-part=np-tl-file]')].map(c => c.innerText),
  who: (tl.closest('.vc-msg').querySelector('.who') || {}).innerText || '',
  inMessage: !!tl.closest('.vc-msg').querySelector('.md'),
  wide: box.scrollWidth > box.clientWidth + 1}"""


def _shot(page, name):
    if not SHOTS.name:
        return
    for scheme in ("light", "dark"):
        _media(page, scheme)
        page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 250));"
                " await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return 1")
        page.shot(SHOTS / f"{name}-{scheme}.png")
    _media(page, "light")


def _tile(page, member, act=None, timeout=15000):
    if act is not None:
        page.js("await until(() => { const a = document.querySelector('.vcall .vc-tile[data-member=" + member
                + "] [data-part=vc-action]'); return " + ("!a" if act == "" else "a && a.innerText.trim() === "
                                                          + json.dumps(act)) + "; }, " + str(timeout) + "); return 1")
    return page.js(TILE % member)


def _panel(page, turn, until=""):
    if until:
        page.js("await until(() => { const r = (() => {" + PANEL % json.dumps(turn) + "})(); return r && (" + until
                + "); }, 15000); return 1")
    return page.js(PANEL % json.dumps(turn))


# Presses the chevron of turn's Timeline in the Chat panel.
def _toggle(page, turn):
    page.js("document.querySelector('.vcall [data-part=vc-chat] [data-part=np-timeline][data-turn=\"" + turn
            + "\"] > button.np-tl-head').click(); return 1")


# The stand-ins every call here uses: the voice engine, the voices ready, the stage's tools.
def _call_page(tmp_path, monkeypatch, name):
    from harness.voice import call, call_route, speech, stage
    from tests.voice.test_voice_call_ui import Engine, _tone

    monkeypatch.setattr(call_route, "ready", lambda: None)
    monkeypatch.setattr(speech, "sample", lambda v: (16000, _tone(0.5)))
    monkeypatch.setattr(stage, "start_install", stage.state)
    monkeypatch.setattr(call, "make_engine", Engine)
    return Page(tmp_path / name, width=1280, height=860, extra_args=(
        "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
        "--autoplay-policy=no-user-gesture-required"))


def _start_call(page, cid, tiles):
    page.js("window.HaskapCall.start('" + cid + "'); await until(() => document.querySelectorAll('.vcall .vc-tile').length === "
            + str(tiles) + ", 30000); window.HaskapCall.current().openPanel('chat');"
            " await until(() => document.querySelectorAll('.vcall [data-part=vc-chat] > *').length > 0, 15000); return 1")


def _end_calls():
    from harness.voice import call

    for x in list(call.CALLS.values()):
        x.ended = True
    call.CALLS.clear()
    with activity._MU:
        activity._TURNS.clear()
        activity._WAITING.clear()


# Haskap works on a call: its tile says each step (search, read, the tests) in place of
# "Thinking…" and the Chat panel's compact Timeline folds the live turn to the step running now;
# its chevron opens the whole rail with the edit's diff; the tests fail ("The tests failed" for a
# few seconds, then the next step; the failed step kept in view with its output); speaking keeps
# "Speaking" with the step as a quieter line; the turn ends (the tile goes back, the Timeline
# folds to "Worked for ... · 5 actions" in Haskap's message); then a question waits for the
# person's yes (the tile and its border in the warning colour, the waiting step) and No answers it.
def test_the_tile_says_what_haskap_does_and_the_chat_panel_shows_its_timeline(
        chat, tmp_path, monkeypatch):  # noqa: F811
    from harness.voice import call

    page = _call_page(tmp_path, monkeypatch, "chrome")
    try:
        cid = _open(page, chat, "The veil over Northern lights is too strong. Make it lighter.")
        _start_call(page, cid, 2)
        before = _tile(page, "haskap")
        assert before["act"] == "" and before["pill"] and not before["wait"], before
        c = call.get(cid)
        rec = activity.Recorder(cid, None, "haskap", "Haskap")
        t = activity.begin_turn(cid, None, "haskap", "Haskap")

        # Searching, then reading: the tile's second line, with the working arcs, no pill.
        a1 = rec.start("workspace_search", {"text": "veil"})
        got = _tile(page, "haskap", "Searching for “veil”")
        assert got["arcs"] and got["tone"] == "run" and got["pill"] == "" and got["name"].startswith("Haskap"), got
        assert got["label"].startswith("Haskap, searching for “veil”"), got
        live = _panel(page, t["id"], "r.attn.length === 1")
        assert live["compact"] and live["button"] and live["expanded"] == "false", live
        assert live["head"].startswith("Working ") and live["head"].endswith("· 1 action"), live
        assert live["attn"][0].startswith("running:Searching for “veil”"), live
        _shot(page, "1-working-search")
        rec.finish(a1, "32 matching lines", False)
        a2 = rec.start("workspace_read", {"path": "@workspace/" + AMB})
        assert _tile(page, "haskap", "Reading page/ambient_background.js")["arcs"]
        rec.finish(a2, AMB + ": characters 0 to 67,998 of 67,998", False)
        a3 = rec.start("workspace_edit", {"path": AMB})
        activity.note_diff(cid, None, AMB, OLD, NEW)
        activity.note(files=[{"path": AMB, "change": "changed"}], meta="1 place")
        rec.finish(a3, "Edited " + AMB, False)

        # The tests run: in plain words on the tile; folded to the running step (closed) in the
        # panel, whose chevron opens the whole rail with the edit's diff.
        a4 = rec.start("workspace_run", {"command": TESTS})
        assert _tile(page, "haskap", "Running the tests")["arcs"]
        live = _panel(page, t["id"], "r.head.endsWith('· 4 actions')")
        assert len(live["attn"]) == 1 and live["attn"][0].startswith("running:Running " + TESTS), live
        assert live["bodies"] == 0, live
        _shot(page, "1-working-tests")
        _toggle(page, t["id"])
        opened = _panel(page, t["id"], "r.expanded === 'true'")
        assert [x.split(":")[0] for x in opened["rail"]] == ["done", "done", "done", "running"], opened
        assert "del:  const CODE_VEIL = 0.6;" in opened["diff"] and "add:  const CODE_VEIL = 0.45;" in opened["diff"], opened
        page.js("document.querySelector('.vcall [data-part=vc-chat] [data-part=np-step][data-kind=edit]').scrollIntoView({block: 'start'}); return 1")
        _shot(page, "3-edit-diff")
        _toggle(page, t["id"])
        _panel(page, t["id"], "r.expanded === 'false'")

        # The tests fail: "The tests failed" in the failed colour with the failed mark; the failed
        # step stays in view, open with its output.
        activity.note(out={"lines": FAIL, "total": 5, "code": 1, "timed_out": False, "saved": ""},
                      meta="exit 1 · 17.9 s · 5 lines")
        rec.finish(a4, "It ended with exit code 1.", True)
        bad = _tile(page, "haskap", "The tests failed")
        assert bad["tone"] == "bad" and bad["mark"] == "failed" and bad["pill"] == "", bad
        failed = _panel(page, t["id"], "r.attn.some(x => x.startsWith('failed:'))")
        assert failed["attn"][0].startswith("failed:Failed: " + TESTS), failed
        assert "1 failed, 3 passed" in failed["term"], failed
        page.js("const f = document.querySelector('.vcall [data-part=vc-chat] .np-tl-failed'); if (f) f.scrollIntoView({block: 'center'}); return 1")
        _shot(page, "4-failed")
        # The next step: the failure stays on the tile for its few seconds first.
        failed_at = time.monotonic()
        a5 = rec.start("workspace_read", {"path": "tests/ui/test_background_frame.py"})
        time.sleep(0.8)
        assert _tile(page, "haskap")["act"] == "The tests failed"
        nxt = _tile(page, "haskap", "Reading ui/test_background_frame.py")
        assert time.monotonic() - failed_at > 3.0 and nxt["tone"] == "run", nxt

        # Speaking while it works: "Speaking" stays (ring, sound bars, pill), the step quieter.
        page.js("const c = window.HaskapCall.current(); c.playing = {member: 'haskap', id: 0, utterance: 'u-test'};"
                " c.caption = {name: 'Haskap', text: 'I have lowered the veil to 0.45. Now I am reading the background tests.', member: 'haskap'};"
                " c.draw(); return 1")
        sp = _tile(page, "haskap")
        assert sp["speaking"] and sp["pill"] == "Speaking" and sp["tone"] == "quiet", sp
        assert sp["act"] == "Reading ui/test_background_frame.py" and sp["label"].startswith("Haskap, speaking, reading"), sp
        _shot(page, "6-speaking")
        page.js("const c = window.HaskapCall.current(); c.playing = null; c.caption = null; c.draw(); return 1")

        # The turn ends with Haskap's message: the tile goes back; the Timeline folds into it.
        rec.finish(a5, "tests/ui/test_background_frame.py: characters 0 to 4,000 of 4,000", False)
        conv = _conv(cid)
        conv.add("planner", DONE_TEXT, spoken=True, voice="Nora")
        conv.save()
        activity.end_turn(cid, None, t, "done")
        c.emit("chat")
        back = _tile(page, "haskap", "", 8000)
        assert back["act"] == "" and back["pill"] and not back["wait"], back
        done = _panel(page, t["id"], "r.state === 'done'")
        assert done["button"] and done["expanded"] == "false" and done["inMessage"], done
        assert done["head"].startswith("Worked for ") and done["head"].endswith("· 5 actions · 1 failed"), done
        assert done["chips"] == [AMB + " · +1 −1"], done
        assert done["who"].startswith("Haskap"), done
        _shot(page, "2-done-folded")
        _toggle(page, t["id"])
        whole = _panel(page, t["id"], "r.expanded === 'true'")
        assert [x.split(":")[0] for x in whole["rail"]] == ["done", "done", "done", "failed", "done"], whole
        assert whole["rail"][1].startswith("done:Read " + AMB), whole
        _shot(page, "2-done-open")
        _toggle(page, t["id"])
        _panel(page, t["id"], "r.expanded === 'false'")

        # The chat's own Timeline of the same turn is as it always was: not compact, its head
        # says what it did.
        chat_tl = page.js("const v = await api('/api/agents/c/" + cid + "'); const t = v.activity.turns.find(x => x.id === '" + t["id"] + "');"
                          " const tl = npTimeline('" + cid + "', t); return {compact: tl.hasAttribute('data-compact'),"
                          " head: tl.querySelector('[data-part=np-tl-head]').innerText.replace(/\\s+/g, ' ').trim()}")
        assert not chat_tl["compact"], chat_tl
        assert chat_tl["head"].endswith("· Searched once, read 2 files, edited 1 file, ran 1 command · 1 failed"), chat_tl

        # A question waits for the person's yes (Haskap's ask_to_do, as its tool asks it): the tile
        # says so in the warning colour, its border too; the Yes and No box shows; the step waits.
        t2 = activity.begin_turn(cid, None, "haskap", "Haskap")
        a6 = rec.start("ask_to_do", {"action": "merge"})
        c._propose({"ok": True, "say": "I'll merge pull request #12. Shall I?",
                    "do": {"route": "merge", "run_id": "run-test"}}, speak=False)
        rec.finish(a6, "The call asks the person.", False)
        conv = _conv(cid)
        conv.add("planner", "The tests pass. Shall I merge pull request #12?", spoken=True, voice="Nora")
        conv.save()
        activity.end_turn(cid, None, t2, "done")
        c.emit("chat")
        wait = _tile(page, "haskap", "Waiting for you · Merge pull request #12")
        assert wait["wait"] and wait["tone"] == "wait" and wait["mark"] == "waiting", wait
        assert wait["border"] == wait["warn"] and wait["color"] == wait["warn"], wait
        assert page.js("return !!document.querySelector('.vcall [data-part=vc-confirm] [data-vc=confirm-no]')")
        ask = _panel(page, t2["id"], "r.attn.length === 1")
        assert ask["head"] == "Waiting for you · 1 action", ask
        assert ask["attn"] == ["waiting:Waiting for your yes: Merge pull request #12"], ask
        page.js("const b = document.querySelector('.vcall [data-part=vc-chat]'); b.scrollTop = b.scrollHeight; return 1")
        _shot(page, "5-approval")
        # No answers it (the call's own box): the step says how it ended; nothing was merged.
        page.click(".vcall [data-part=vc-confirm] [data-vc=confirm-no]")
        gone = _tile(page, "haskap", "", 15000)
        assert not gone["wait"], gone
        answered = _panel(page, t2["id"], "!r.attn.length")
        assert answered["head"].startswith("Worked for ") and answered["head"].endswith("· 1 action"), answered
        steps = [a for x in page.js("return (await api('/api/agents/c/" + cid + "')).activity.turns")
                 for a in x["actions"] if a["id"] == a6["id"]]
        assert steps and steps[0]["state"] == "done" and steps[0]["meta"] == "you said no", steps
        assert not page.errors, page.errors
    finally:
        _end_calls()
        page.close()


# A guest on the call works on its own turn: its tile shows its own step, Haskap's does not; its
# message in the Chat panel has its own Timeline. In Sharing the strip's small tiles keep the step,
# cut short, the avatar smaller and higher, without the voice's name.
def test_a_guests_tile_shows_its_own_step_and_the_strip_keeps_it(chat, tmp_path,  # noqa: F811
                                                                  monkeypatch):
    from harness.voice import call

    page = _call_page(tmp_path, monkeypatch, "chrome-group")
    try:
        cid = _open(page, chat, "The veil over Northern lights is too strong. Make it lighter.")
        groupchat.invite(cid, "critic", available=BOTH)
        _start_call(page, cid, 3)
        assert call.get(cid) is not None
        t = activity.begin_turn(cid, None, "critic", "Critic")
        rec = activity.Recorder(cid, None, "critic", "Critic")
        c0 = rec.start("workspace_search", {"text": "CODE_VEIL"})
        rec.finish(c0, "3 matching lines", False)
        rec.start("workspace_read", {"path": "tests/ui/test_background_frame.py"})
        critic = _tile(page, "critic", "Reading ui/test_background_frame.py")
        assert critic["arcs"] and critic["pill"] == "" and critic["label"].startswith("Critic, reading"), critic
        assert _tile(page, "haskap")["act"] == ""
        own = _panel(page, t["id"], "r.attn.length === 1")
        assert own["who"] == "Critic" and own["head"].endswith("· 2 actions"), own
        assert own["attn"][0].startswith("running:Reading tests/ui/test_background_frame.py"), own
        assert not critic["side"] and not own["wide"], (critic, own)
        _shot(page, "8-group")

        # Sharing: the strip keeps the step, cut short (its whole words in its title).
        page.js("document.querySelector('.vcall [data-vc=shared]').click();"
                " await until(() => document.querySelector('.vcall [data-part=vc-strip] .vc-tile[data-member=critic] [data-part=vc-action]'), 15000); return 1")
        strip = page.js("const t = document.querySelector('.vcall [data-part=vc-strip] .vc-tile[data-member=critic]');"
                        " const w = t.querySelector('.vc-act-w'), av = t.querySelector('.vc-av'), v = t.querySelector('.vc-name .v');"
                        " return {title: t.querySelector('[data-part=vc-action]').title, cut: w.scrollWidth > w.clientWidth,"
                        " inside: w.getBoundingClientRect().right <= t.getBoundingClientRect().right,"
                        " av: Math.round(av.getBoundingClientRect().width), voice: v ? getComputedStyle(v).display : 'none'}")
        assert strip["title"] == "Reading ui/test_background_frame.py" and strip["cut"] and strip["inside"], strip
        assert strip["av"] == 34 and strip["voice"] == "none", strip
        _shot(page, "9-sharing")
        activity.end_turn(cid, None, t, "done")
        assert not page.errors, page.errors
    finally:
        _end_calls()
        page.close()
