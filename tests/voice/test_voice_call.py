# tests/voice/test_voice_call.py
# Purpose: Checks the voice call (harness.voice.call, call_tools, call_route) offline: each member has a voice no other member has; the person talking stops the member speaking at once (barge-in) unless muted; "invite the Reviewer" brings it in with its own voice; what a member shares reaches the stage and the chat; everything spoken is in the chat, marked spoken with its voice; leaving keeps the conversation as chat; a live call keeps the conversation's session open however long it is quiet (harness.haskap_agents.conversation's idle reaper); and an action asked for on a call waits for the person's approval, then takes typed chat's route.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Stand-ins only: the speech engine is FakeEngine (no model loads: a sentence's clip is a few
# bytes; the listener hears "speech" in bytes that say so; the transcription is the bytes' text);
# the members' turns are real (harness.haskap_agents: planner and groupchat) on fake host
# sessions that call the real MCP tools over the socket (tests.haskap_agents' opener).

from __future__ import annotations

import io
import json
import threading
import time

import pytest

from harness.haskap_agents import planner
from harness.voice import call, call_route, choices, speakable, speech
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, _error, opener


# The speech engine stand-in. say: one clip per sentence (16 bytes at 16 kHz), each waiting for
#   a permit of gate (a semaphore) when one is given (so a test can talk over it); hear: b"SPEECH..." is someone talking,
#   b"SAID:<words>" an utterance that ended; transcribe: the utterance's words.
class FakeEngine:
    def __init__(self):
        self.said: list[tuple[str, str]] = []     # (voice id, sentence)
        self.gate: threading.Semaphore | None = None
        self.started = threading.Event()
        self.closed = False
        self.resets = 0

    def say(self, text, v, cancel):
        for shown, _said in speakable.prepare(text):
            if self.gate is not None:
                self.started.set()
                while not self.gate.acquire(timeout=0.02):
                    if cancel.is_set():
                        return
            if cancel.is_set():
                return
            self.said.append((v.id, shown))
            yield shown, 16000, b"\0\1" * 8

    def hear(self, pcm):
        if pcm.startswith(b"SAID:"):
            return {"speech": False, "segments": [pcm[5:]]}
        return {"speech": pcm.startswith(b"SPEECH"), "segments": []}

    def transcribe(self, pcm):
        return pcm.decode()

    def reset(self):
        self.resets += 1

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    from harness.haskap_agents import groupchat

    monkeypatch.setattr(call, "PLAY_SLACK", 0.0)
    # A guest's catalog skill, without its catalog source fetched here.
    monkeypatch.setattr(groupchat, "skill_text", lambda g: f"# {g.skill}\nThe skill.")
    # The plan's entries count as installed (nothing is installed in a test).
    monkeypatch.setattr(planner, "install_problems", lambda doc, steps: [])
    yield
    for c in list(call.CALLS.values()):
        c.ended = True
    call.CALLS.clear()
    # No test's live conversation is left for another's idle pass to find (whether one looks
    # idle there depends on how long this computer has been up).
    from harness.haskap_agents import conversation

    conversation._LIVE.clear()


VERDICT = {"verdict": "concerns", "summary": "No art step.", "points": ["add one"]}


# Returns: (conversation id, the opener, the sessions made): a conversation with a proposed
#   plan; scripts are the sessions opened after the first one (each a list of turns).
def _conversation(tmp_path, *scripts):
    op, made = opener([[("call", "propose_task", TASK), ("text", "Proposed.")]], *scripts)
    v = planner.start("Make me a platformer", CLAUDE, root=tmp_path, opener=op)
    return v["id"], op, made


def _start(tmp_path, cid, op, engine=None):
    return call.start(cid, engine=engine or FakeEngine(),
                      agents=call.Agents(root=tmp_path, opener=op))


def _messages(tmp_path, cid):
    return planner.get(cid, root=tmp_path)["messages"]


def test_each_member_has_a_voice_no_other_member_has(tmp_path):
    pinned = speech.voices()
    assert len(pinned) >= 6 and len({v.id for v in pinned}) == len(pinned)
    assert all(v.name and v.sounds for v in pinned)
    got = speech.assign(["haskap", "critic", "reviewer", "red-team", "assumptions",
                         "explainer"])
    assert len({v.id for v in got.values()}) == 6
    assert got["haskap"].id == speech.haskap_voice().id == pinned[0].id
    # Haskap's voice is the setting voice.haskap_voice; the guests' never take it.
    speech.set_haskap_voice("owen")
    assert choices.saved()["haskap_voice"] == {"source": "local", "voice": "owen"}
    got = speech.assign(["critic", "haskap", "reviewer"])
    assert got["haskap"].name == "Owen" and "owen" not in {got["critic"].id,
                                                            got["reviewer"].id}
    # A voice kept for the call stays its member's when another joins.
    again = speech.assign(["haskap", "critic", "reviewer", "explainer"],
                          {k: v.id for k, v in got.items()})
    assert {k: v.id for k, v in again.items() if k != "explainer"} == \
        {k: v.id for k, v in got.items()}
    assert again["explainer"].id not in {v.id for v in got.values()}
    with pytest.raises(ValueError):
        speech.set_haskap_voice("nobody")
    with pytest.raises(ValueError):
        speech.set_haskap_voice("owen", source="nowhere")
    # No local voice is named like another source's (ChatGPT's) voices.
    assert not {v.name for v in pinned} & set(speech.OTHER_NAMES)
    # Choosing voice input's model keeps Haskap's voice (and the other way round).
    choices.mark_failed("whisper-small", "x")
    assert choices.saved()["haskap_voice"] == {"source": "local", "voice": "owen"}

    cid, op, _made = _conversation(tmp_path, [[("text", "Hi.")]],
                                  [[("call", "give_verdict", VERDICT), ("text", "Hm.")]],
                                  [[("call", "give_verdict", VERDICT), ("text", "Ok.")]])
    c = _start(tmp_path, cid, op)
    assert c.invite("critic") and c.invite("reviewer")
    rows = [m for m in c.view()["call"]["members"] if m["kind"] != "person"]
    assert [m["name"] for m in rows] == ["Haskap", "Critic", "Reviewer"]
    assert rows[0]["voice_name"] == "Owen"
    assert len({m["voice"] for m in rows}) == 3 and all(m["voice"] for m in rows)
    assert [m["initials"] for m in rows] == ["H", "C", "R"]


def test_talking_over_a_member_stops_it_at_once_unless_muted(tmp_path):
    long = ("First, the plan has four steps. Second, the art comes before the build. "
            "Third, Godogen builds the game. Fourth, you approve it at the end.")
    cid, op, _made = _conversation(tmp_path, [[("text", long)], [("text", long)]])
    eng = FakeEngine()
    eng.gate = threading.Semaphore(0)
    c = _start(tmp_path, cid, op, eng)
    t = threading.Thread(target=c.route, args=("Tell me the plan.", True))
    t.start()
    assert eng.started.wait(10)
    eng.gate.release()                  # the first sentence is made and offered ...
    for _ in range(200):
        if any(e["type"] == "clip" for e in c.events):
            break
        time.sleep(0.01)
    assert c.view()["call"]["talk"]["member"] == "haskap"
    # ... and the person starts talking while Haskap speaks: it stops at once.
    got = c.hear(b"SPEECH" + b"\0" * 64, playing=1)
    assert got == {"speech": True, "barge": True}
    t.join(10)
    assert not t.is_alive()
    barge = [e for e in c.events if e["type"] == "barge"]
    assert barge and barge[0]["text"] == "You started talking, so Haskap stopped"
    assert barge[0]["clips"] == [1]
    assert len(eng.said) == 1           # nothing more of its reply was made
    assert c.view()["call"]["talk"] is None
    assert [e for e in c.events if e["type"] == "done"][-1]["stopped"] is True
    # Muted: talking stops nobody (and nothing is heard).
    c.set_muted(True)
    assert eng.resets == 1
    eng.gate = None
    eng.said.clear()
    t = threading.Thread(target=c.route, args=("Again.", True))
    t.start()
    for _ in range(300):
        if c.talk is not None or eng.said:
            break
        time.sleep(0.01)
    assert c.hear(b"SPEECH" + b"\0" * 64) == {"speech": False, "barge": False}
    t.join(10)
    assert len([e for e in c.events if e["type"] == "barge"]) == 1


def test_saying_invite_the_reviewer_brings_it_in_with_its_own_voice(tmp_path, acting_on):
    # (Sessions in the order they open: the Reviewer's, then Haskap's reply.)
    cid, op, made = _conversation(
        tmp_path,
        [[("call", "give_verdict", VERDICT), ("text", "The plan has no art step.")]],
        [[("text", "Agreed: I add an art step.")]])
    eng = FakeEngine()
    c = _start(tmp_path, cid, op, eng)
    # Said, heard when the person stops talking, transcribed, and worked through in order.
    c.hear(b"SAID:Yes, and invite the Reviewer too.")
    for _ in range(500):
        if any(e["type"] == "done" and e["member"] == "haskap" for e in c.events):
            break
        time.sleep(0.02)
    names = [m["name"] for m in c.view()["call"]["members"]]
    assert names == ["Haskap", "Reviewer", "You"]
    reviewer = c.member("reviewer")
    assert reviewer.voice.id != c.member("haskap").voice.id
    msgs = _messages(tmp_path, cid)
    said = [(m["who"], m["text"]) for m in msgs]
    i = said.index(("person", "Yes, and invite the Reviewer too."))
    assert msgs[i]["spoken"] is True
    assert said.index(("system", "Reviewer joined the conversation")) > i
    guest = next(m for m in msgs if m["who"] == "guest")
    assert (guest["text"], guest["spoken"], guest["voice"]) == (
        "The plan has no art step.", True, reviewer.voice.name)
    assert said[-1] == ("planner", "Agreed: I add an art step.")
    # Both spoke, in turn, each with its own voice.
    assert [v for v, _ in eng.said] == [reviewer.voice.id, c.member("haskap").voice.id]
    captions = [e for e in c.events if e["type"] == "caption"]
    assert captions[0]["name"] == "You"
    assert [e["name"] for e in c.events if e["type"] == "clip"] == ["Reviewer", "Haskap"]
    # The guest was cold-started on the plan with the person's words, and saw the call's note.
    assert "invite the Reviewer" in made[1].texts[0] and "[Voice call]" in made[1].texts[0]
    # "Remove the Reviewer" lets it go.
    c.route("Remove the Reviewer, thanks.", spoken=True)
    assert c.member("reviewer") is None
    assert ("system", "Reviewer left · you said it can go") in [
        (m["who"], m["text"]) for m in _messages(tmp_path, cid)]


def test_what_haskap_shares_reaches_the_stage_and_the_chat(tmp_path):
    cid, op, made = _conversation(tmp_path, [[
        ("names",),
        ("call", "share_on_stage", {"what": "plan"}),
        ("call", "share_on_stage", {"what": "run"}),
        ("call", "share_on_stage", {"what": "file", "file": "nothing.png"}),
        ("text", "Here is the plan.")]])
    assert not _error(made[0].results[0])[0], made[0].results[0]
    c = _start(tmp_path, cid, op)
    c.route("Show me the plan.", spoken=True)
    session = made[1]
    assert {"share_on_stage", "present_deck", "draw_on_stage", "page_stage", "clear_ink",
            "ask_person", "invite_guest"} <= set(session.listed)
    assert not _error(session.results[0])[0], session.results[0]
    assert _error(session.results[1]) == (True, "This conversation has no such run.")
    assert _error(session.results[2])[0]
    st = c.view()["call"]["stage"]
    assert st["kind"] == "plan" and st["by"] == "Haskap"
    assert [s["entry"] for s in st["steps"]] == ["superpowers", "gitleaks"]
    assert [e for e in c.events if e["type"] == "stage"][-1]["stage"]["kind"] == "plan"
    card = next(m for m in _messages(tmp_path, cid) if m.get("shared"))
    assert (card["who"], card["text"]) == ("system", "Haskap shared the plan")
    assert card["shared"]["kind"] == "plan"
    # The turn was told it is on a call, what is shown, and the stage skill.
    text = session.texts[-1]
    assert "[Voice call] You are Haskap" in text and "Shown now: nothing" in text
    assert "# The call's stage" in text and "[[slide 3]]" in text


def test_everything_spoken_is_in_the_chat_marked_spoken_with_its_voice(tmp_path):
    cid, op, _made = _conversation(tmp_path, [[("text", "Sure. I will **add** an art step.")],
                                             [("text", "Typed back.")]])
    eng = FakeEngine()
    c = _start(tmp_path, cid, op, eng)
    c.route("Can you add an art step?", spoken=True)
    msgs = _messages(tmp_path, cid)
    assert ("system", "Voice call started") in [(m["who"], m["text"]) for m in msgs]
    you = next(m for m in msgs if m["text"] == "Can you add an art step?")
    assert you["who"] == "person" and you["spoken"] is True
    reply = msgs[-1]
    assert (reply["who"], reply["spoken"], reply["voice"]) == ("planner", True, "Nora")
    # What was said aloud is the reply, without its Markdown, as the captions show it.
    assert eng.said == [("nora", "Sure."), ("nora", "I will add an art step.")] or \
        eng.said == [("nora", "Sure. I will add an art step.")]
    # Typing during the call is answered aloud too, the typed message not marked spoken.
    c.route("typed words", spoken=False)
    msgs = _messages(tmp_path, cid)
    typed = next(m for m in msgs if m["text"] == "typed words")
    assert "spoken" not in typed and msgs[-1]["spoken"] is True


def test_leaving_ends_the_call_and_the_conversation_goes_on_as_chat(tmp_path):
    cid, op, made = _conversation(tmp_path, [[("text", "On the call.")]],
                                  [[("names",), ("text", "Back to typing.")]])
    eng = FakeEngine()
    c = _start(tmp_path, cid, op, eng)
    c.route("Hello there.", spoken=True)
    c.invite("critic")
    c.leave()
    assert eng.closed and call.get(cid) is None
    v = planner.get(cid, root=tmp_path)
    said = [(m["who"], m["text"]) for m in v["messages"]]
    assert said[-1][0] == "system" and said[-1][1].startswith("Voice call ended · ")
    assert ("planner", "On the call.") in said and v["guests"] == []
    assert ("system", "Critic left · the call ended") in said
    assert v["call"]["live"] is False
    # The next message is plain chat: no call note, no call tools.
    v = planner.say(cid, "Now I type.", root=tmp_path, opener=op)
    assert v["messages"][-1]["text"] == "Back to typing." and "spoken" not in v["messages"][-1]
    last = made[-1]
    assert "[Voice call]" not in last.texts[-1]
    assert "share_on_stage" not in last.listed and "ask_person" not in last.listed


# The idle reaper (harness.haskap_agents.conversation.close_idle) never closes the session of a
# conversation whose call is live, however long the call is quiet; once it ends, the rule
# applies again.
def test_a_live_call_keeps_its_conversations_session_open(tmp_path, monkeypatch):
    from harness.haskap_agents import conversation

    now = [100_000.0]
    monkeypatch.setattr(conversation, "_clock", lambda: now[0])
    cid, op, _made = _conversation(tmp_path, [[("text", "On the call.")]])
    c = _start(tmp_path, cid, op)
    c.route("Hello there.", spoken=True)
    live = conversation._LIVE[cid]
    s = live.session
    now[0] += 10 * conversation.IDLE_SECONDS
    assert conversation.close_idle() == [] and live.session is s and not s.closed
    # Ended some other way than leaving (its session still open): the rule applies again.
    c.ended = True
    assert call.get(cid) is None
    assert conversation.close_idle() == [cid] and s.closed


def test_an_action_asked_for_on_a_call_needs_the_same_approval_as_in_chat(tmp_path,
                                                                           monkeypatch):
    from harness.ui import plan_runs

    started = []

    def start(state, cid, body):
        started.append((state, cid, body))
        return 202, {"run_id": "run-1"}

    monkeypatch.setattr(plan_runs, "start", start)
    cid, op, made = _conversation(tmp_path, [[
        ("names",),
        ("call", "ask_person", {"action": "start_run", "why": "the plan is ready"}),
        ("text", "I asked you to start it.")], [
            ("call", "ask_person", {"action": "start_run"}),
            ("text", "Asked again.")]])
    state = object()
    c = call.start(cid, engine=FakeEngine(), agents=call.Agents(root=tmp_path, opener=op),
                   state=state)
    c.route("Start the run.", spoken=True)
    # No tool of a member starts a run: it asks, and nothing has started.
    assert not {"start_run", "start_plan", "pause_run"} & set(made[1].listed)
    assert started == []
    reqs = c.view()["call"]["requests"]
    assert len(reqs) == 1 and reqs[0]["action"] == "start_run" and reqs[0]["by"] == "Haskap"
    assert reqs[0]["text"] == "Haskap asks to start the plan's run."
    assert ("system", "Haskap asks to start the plan's run. It waits for your answer.") in [
        (m["who"], m["text"]) for m in _messages(tmp_path, cid)]
    # Approving takes the plan's Start route of typed chat: the same body its Start button
    # sends (the version read, the plan's own workflow, a request id), with the server's state,
    # so the approval mode, the checks and the form's refusals are the same.
    status, out = c.decide(reqs[0]["id"], True)
    assert status == 202 and out["run_id"] == "run-1"
    assert started == [(state, cid, {"task_version": 1, "workflow": "plan",
                                     "request_id": f"call-{reqs[0]['id']}"})]
    assert c.view()["call"]["stage"] is None          # showing it is Haskap's to do
    assert c.decide(reqs[0]["id"], True)[0] == 409          # answered once
    # Refused by the route (its checks): nothing starts, and the call says why.
    monkeypatch.setattr(plan_runs, "start",
                        lambda s, i, b: (409, {"error": "Install Godogen first."}))
    c.route("Start it again.", spoken=True)
    rid = c.view()["call"]["requests"][0]["id"]
    status, out = c.decide(rid, True)
    assert status == 409 and out["error"] == "Install Godogen first."
    assert ("system", "The run did not start: Install Godogen first.") in [
        (m["who"], m["text"]) for m in _messages(tmp_path, cid)]


def test_not_now_leaves_the_action_undone(tmp_path, monkeypatch):
    from harness.ui import plan_runs

    monkeypatch.setattr(plan_runs, "start", lambda *a: pytest.fail("started"))
    cid, op, made = _conversation(tmp_path, [[
        ("call", "ask_person", {"action": "remove_member", "member": "Critic"}),
        ("call", "ask_person", {"action": "start_run"}), ("text", "Asked.")]],
        [[("call", "give_verdict", VERDICT), ("text", "Hm.")]])
    c = _start(tmp_path, cid, op)
    c.route("Hello.", spoken=True)
    assert _error(made[1].results[0])[0]                 # the Critic is not on the call
    rid = c.view()["call"]["requests"][0]["id"]
    assert c.decide(rid, False)[0] == 200
    assert c.view()["call"]["requests"] == []
    assert "You said not now: Haskap asks to start the plan's run." in [
        m["text"] for m in _messages(tmp_path, cid)]


# Checks that a question on a call is its own step, waiting where the person sees it, also when this
# thread holds a call left behind: another conversation's whose answer never came, or an ended one of
# this conversation.
@pytest.mark.parametrize("left", ["another", "ended"])
def test_a_question_on_a_call_never_goes_to_a_step_left_behind(tmp_path, left):
    from harness.haskap_agents import activity

    cid, op, _made = _conversation(tmp_path)
    c = _start(tmp_path, cid, op)
    of = cid if left == "ended" else "another"
    old = activity.Recorder(of, tmp_path, "haskap", "Haskap").start("ask_person", {})
    if left == "ended":
        activity.end_turn(cid, tmp_path, activity._LOCAL.call[2])
    aid = c._waits("Merge pull request #12")
    steps = {a["id"]: a for t in planner.get(cid, root=tmp_path)["activity"]["turns"] for a in t["actions"]}
    assert aid != old["id"] and (steps[aid]["tool"], steps[aid]["state"]) == ("ask_to_do", "waiting")


# Each question on a call that waits for the person's yes is a step of the conversation's
# activity that waits (the call's tiles and the Chat panel's Timeline show it): Haskap's
# ask_person until Not now, an action said back until No, one left open when the call ends.
# Nothing is done without the yes, as before.
def test_a_question_on_a_call_is_a_step_waiting_for_the_persons_yes(tmp_path, monkeypatch):
    from harness.ui import plan_runs
    from harness.voice import call_actions

    monkeypatch.setattr(plan_runs, "start", lambda *a: pytest.fail("started"))
    monkeypatch.setattr(call_actions, "execute", lambda *a: pytest.fail("acted"))
    cid, op, _made = _conversation(tmp_path, [[
        ("call", "ask_person", {"action": "start_run"}), ("text", "Asked.")]])
    c = _start(tmp_path, cid, op)
    c.route("Start the run.", spoken=True)

    # The last ``tool`` action of the conversation, once its state is ``state`` (the call records
    # them on its own thread: waited for, up to 30 s).
    def step(tool, state=None):
        import time

        deadline = time.monotonic() + 30
        while True:
            acts = [a for t in planner.get(cid, root=tmp_path)["activity"]["turns"]
                    for a in t["actions"] if a["tool"] == tool]
            if acts and (state is None or acts[-1]["state"] == state) \
                    or time.monotonic() > deadline:
                return acts[-1]
            time.sleep(0.05)

    ask = step("ask_person", "waiting")
    assert (ask["kind"], ask["state"], ask["target"]) == ("ask_yes", "waiting",
                                                         "Start the plan's run")
    req = c.view()["call"]["requests"][0]
    assert req["what"] == "Start the plan's run"
    assert c.decide(req["id"], False)[0] == 200
    ask = step("ask_person", "done")
    assert (ask["state"], ask["meta"]) == ("done", "you said not now")
    # An action said back (Haskap's ask_to_do, or said by voice): waiting until No.
    c._propose({"ok": True, "say": "I'll merge pull request #12. Shall I?",
                "do": {"route": "merge", "run_id": "run-1"}}, speak=False)
    v = c.view()["call"]
    assert v["confirm"]["what"] == "Merge pull request #12"
    said = step("ask_to_do", "waiting")
    assert (said["state"], said["target"], said["who"]) == ("waiting", "Merge pull request #12",
                                                           "haskap")
    c._confirmed(v["confirm"]["id"], False)
    said = step("ask_to_do", "done")
    assert (said["state"], said["meta"]) == ("done", "you said no")
    assert c.view()["call"]["confirm"] is None
    # Left open when the call ends: not answered.
    c._propose({"ok": True, "say": "I'll pause “Tests” when the step running now ends. Shall I?",
                "do": {"route": "pause", "run_id": "run-1"}}, speak=False)
    c.leave()
    left = step("ask_to_do", "stopped")
    assert (left["state"], left["meta"]) == ("stopped", "the call ended")


# ---------------------------------------------------------------- the page's requests

def _post(path, body, state=None):
    raw = json.dumps(body).encode()
    return call_route.post(path, len(raw), io.BytesIO(raw), state)


def test_the_routes_start_follow_and_leave_a_call(tmp_path, monkeypatch):
    cid, op, _made = _conversation(tmp_path, [[("text", "Hello, I am Haskap.")]])
    monkeypatch.setattr(call, "make_engine", FakeEngine)
    agents = call.Agents
    monkeypatch.setattr(call, "Agents", lambda: agents(root=tmp_path, opener=op))
    # The first call installs the voices: the page is told and asks again.
    monkeypatch.setattr(call_route, "ready", lambda: (202, {"speech": {"state": "installing",
                                                                        "done": 1, "total": 9}}))
    assert _post("/api/voice/call", {"op": "start", "c": cid}) == (
        202, {"speech": {"state": "installing", "done": 1, "total": 9}})
    monkeypatch.setattr(call_route, "ready", lambda: None)
    status, v = _post("/api/voice/call", {"op": "start", "c": cid})
    assert status == 200 and v["call"]["id"] == cid and v["call"]["title"]
    assert call_route.get("/api/voice/call", {"c": [cid], "after": ["0"]})[1]["seq"] >= 1
    import base64

    pcm = base64.b64encode(b"SAID:Hi Haskap.").decode()
    assert _post("/api/voice/call", {"op": "audio", "c": cid, "pcm": pcm}) == (
        200, {"speech": False, "barge": False})
    for _ in range(300):
        clips = [e for e in call.get(cid).events if e["type"] == "clip"]
        if clips:
            break
        time.sleep(0.02)
    got = call_route.get("/api/voice/call/clip", {"c": [cid], "n": [str(clips[0]["id"])]})
    assert got[0] == 200 and got[2] == "audio/wav" and got[1][:4] == b"RIFF"
    assert _post("/api/voice/call", {"op": "mute", "c": cid, "on": True})[1]["call"]["muted"]
    assert _post("/api/voice/call", {"op": "typed", "c": cid, "text": " "})[0] == 400
    assert _post("/api/voice/call", {"op": "invite", "c": cid, "guest": "nobody"})[0] == 400
    assert _post("/api/voice/call", {"op": "leave", "c": cid}) == (200, {"ended": True})
    assert call_route.get("/api/voice/call", {"c": [cid]})[0] == 404
    assert _post("/api/voice/call", {"op": "start", "c": "planner-nothing"})[0] == 404
    assert call_route.post("/api/voice/call", 10 ** 7, io.BytesIO(b""))[0] == 413


def test_haskaps_voice_is_a_setting_with_a_sample(monkeypatch):
    status, v = call_route.get("/api/voice/voices", {})
    assert status == 200 and v["haskap_voice"] == {"source": "local", "voice": "nora"}
    assert [x["name"] for x in v["voices"]][:3] == ["Nora", "Iris", "Owen"]
    assert _post("/api/voice/voices", {"op": "haskap_voice", "voice": "iris"}) == (
        200, {"haskap_voice": {"source": "local", "voice": "iris"}, "name": "Iris"})
    assert call_route.get("/api/voice/voices", {})[1]["haskap_voice"] == {
        "source": "local", "voice": "iris"}
    assert _post("/api/voice/voices", {"op": "haskap_voice", "voice": "x"})[0] == 400
    monkeypatch.setattr(call_route, "ready", lambda: None)
    monkeypatch.setattr(speech, "sample", lambda v: (16000, b"\0\0" * 10))
    status, out = _post("/api/voice/voices", {"op": "listen", "voice": "iris"})
    import base64

    assert status == 200 and base64.b64decode(out["audio"])[:4] == b"RIFF"


def test_the_speech_pins_are_complete_and_apart_from_voice_inputs():
    from harness.voice import runtime

    rows = speech.wanted()
    assert {r[1] for r in rows} == {"model.int8.onnx", "voices.bin", "tokens.txt",
                                    "lexicon-us-en.txt", "LICENSE", "silero_vad.onnx",
                                    "smart-turn-v3.2-cpu.onnx", "lexicon-zh.txt",
                                    "phone-zh.fst", "date-zh.fst", "number-zh.fst",
                                    # (eSpeak NG's wheel for this computer and its GPL text.)
                                    speech._url_name(speech.phonemizer_files()[0]["url"]),
                                    "COPYING",
                                    # (Japanese's reader: its packages for this computer.)
                                    *(speech._url_name(f["url"])
                                      for f in speech.japanese_files())}
    # Kokoro, the VAD and the check clip are from csukuangfj; Smart Turn is Pipecat's own model;
    # eSpeak NG is PyPI's wheel and its release's COPYING.
    assert all(len(r[4]) == 64 for r in rows)
    assert all(r[2].startswith("https://huggingface.co/") and "/resolve/" in r[2] for r in rows
               if r[0] not in (speech.PHONEMIZER, speech.JAPANESE))
    assert all(r[2].startswith("https://huggingface.co/csukuangfj/") for r in rows
               if r[0] not in (speech.SMART_TURN, speech.PHONEMIZER, speech.JAPANESE))
    assert {r[2].split("/")[2] for r in rows if r[0] == speech.JAPANESE} == {
        "files.pythonhosted.org"}
    assert {r[2].split("/")[2] for r in rows if r[0] == speech.PHONEMIZER} == {
        "files.pythonhosted.org", "raw.githubusercontent.com"}
    decl = runtime.declared()
    assert decl["speech"]["licence"] == "Apache-2.0" and decl["speech"]["vad"]["licence"] == "MIT"
    # Voice input's folder does not change when the call's speech pins do.
    changed = {**decl, "speech": {**decl["speech"], "revision": "0" * 40}}
    assert runtime.digest(changed) == runtime.digest(decl)
    assert speech.digest({**decl["speech"], "revision": "0" * 40}) != speech.digest()
    st = speech.state()
    assert st["state"] in ("no_engine", "not_installed", "ready")


# A second voice source (as ChatGPT's realtime voice will be) plugs in as a VoiceSource: Haskap's
# voice is saved as {source, voice}, the call opens that source once and says Haskap's words with
# it; guests keep local voices; a source that cannot be used falls back to a local voice.
def test_another_voice_source_says_haskaps_words(tmp_path, monkeypatch):
    said = []

    class Remote(speech.VoiceSource):
        id, name = "remote", "Remote voice"
        why = ""

        def voices(self):
            return [speech.Voice("vale", "Vale", 0, "", source="remote")]

        def refusal(self):
            return self.why

        def open(self):
            class Speaker:
                def say(self, text, v, cancel):
                    said.append((v.id, text))
                    yield text, 24000, b"\0\0" * 4

                def close(self):
                    said.append("closed")
            return Speaker()

    src = Remote()
    monkeypatch.setitem(speech.SOURCES, "remote", src)
    speech.set_haskap_voice("vale", source="remote")
    assert choices.saved()["haskap_voice"] == {"source": "remote", "voice": "vale"}
    cid, op, _made = _conversation(tmp_path, [[("text", "From afar.")], [("text", "Local now.")]])
    eng = FakeEngine()
    c = _start(tmp_path, cid, op, eng)
    c.invite("critic")
    assert c.member("haskap").voice.source == "remote"
    assert c.member("critic").voice.source == "local"
    c.route("Hello.", spoken=True)
    assert said == [("vale", "From afar.")] and eng.said == []
    assert _messages(tmp_path, cid)[-1]["voice"] == "Vale"
    c.leave()
    assert said[-1] == "closed"
    # Not usable now: Haskap speaks with a local voice no member has, and the call says so.
    src.why = "sign in to ChatGPT first"
    assert speech.haskap_voice().source == "local"
    c2 = call.Call(cid, engine=eng, agents=call.Agents(root=tmp_path, opener=op))
    m = call.Member("haskap", "Haskap", "haskap", src.voices()[0])
    c2.members = [m]
    assert c2.speaker_for(m) is eng and m.voice.source == "local"
    assert "sign in to ChatGPT first" in c2.events[0]["text"]


# Each member's voice is its own setting {member, source, voice}: a guest's chosen voice is kept
# unless another member has it, and no two members share one across sources.
def test_each_member_may_have_its_own_voice_setting(tmp_path, monkeypatch):
    class Remote(speech.VoiceSource):
        id, name = "remote", "Remote voice"

        def voices(self):
            return [speech.Voice("vale", "Vale", 0, "", source="remote")]

    monkeypatch.setitem(speech.SOURCES, "remote", Remote())
    speech.set_member_voice("critic", "vale", "remote")
    speech.set_member_voice("reviewer", "hazel")
    assert speech.member_choice("critic") == {"member": "critic", "source": "remote",
                                              "voice": "vale"}
    assert choices.saved()["member_voices"]["reviewer"] == {"source": "local", "voice": "hazel"}
    got = speech.assign(["haskap", "critic", "reviewer", "explainer"])
    assert (got["critic"].id, got["reviewer"].id, got["haskap"].id) == ("vale", "hazel", "nora")
    assert len({v.id for v in got.values()}) == 4 and len({v.name for v in got.values()}) == 4
    # Two members asking for one voice: the first keeps it, the other gets a free local voice.
    speech.set_member_voice("explainer", "hazel")
    got = speech.assign(["haskap", "reviewer", "explainer"])
    assert got["reviewer"].id == "hazel" and got["explainer"].id not in ("hazel", "nora")
    assert _post("/api/voice/voices", {"op": "member_voice", "member": "critic",
                                       "voice": "owen"}) == (
        200, {"member": "critic", "source": "local", "voice": "owen", "name": "Owen"})
    assert _post("/api/voice/voices", {"op": "member_voice", "member": "nobody",
                                       "voice": "owen"})[0] == 400
    rows = call_route.get("/api/voice/voices", {})[1]["members"]
    assert {"member": "critic", "source": "local", "voice": "owen"} in rows
