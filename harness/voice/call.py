# harness/voice/call.py
# Purpose: The voice call of a conversation with Haskap: who is on it and with which voice, taking turns (one member speaks at a time), what the person says heard and turned into text, each reply said aloud as it is made, the person talking over a member (barge-in), inviting and removing members, what is shared on the stage, the actions members ask the person to approve, and approvals and run changes the person says (said back in one sentence, done only on their yes), all in the person's language.
# Used by: harness.voice.call_route (the page's /api/voice/call), harness.haskap_agents (the
#   call's tools and the line a member is told while a call is on: harness.voice.call_tools),
#   tests/voice/test_voice_call.py.
#
# A call belongs to its conversation (one call per conversation, in this process): everything
# said on it is a message of that conversation, marked spoken with the voice that said it; each
# member's turn is the conversation's own turn (Haskap's planner turn, a guest's cold start with
# the guest-memory setting, harness.haskap_agents.groupchat), with the same tools, checks and
# limits as typed chat, plus the call's few tools (call_tools: share on the stage, ask the person
# to approve an action, invite a member). Leaving ends the call; the conversation goes on as
# chat, and the guests who joined for the call leave it.
#
# Turn-taking: what the person says or types goes into one queue, worked through in order on
# the call's own thread; a member's reply is said sentence by sentence (each sentence's clip is
# offered to the page as soon as it is made, so playback starts before the whole reply is) and
# the next member speaks only after the page played the last clip (or the clips' length passed).
# Barge-in: the page sends the microphone in short pieces; the listener (Silero VAD) says when
# someone talks; when the person talks while a member speaks (and is not muted), that member
# stops at once: its sentences not yet played are dropped, the rest of its reply is not made, and
# the page is told ("You started talking, so Haskap stopped"). What the person said is
# transcribed (voice input's model) when they stop, and goes into the queue. Words heard that are
# only the member's own last sentences (its voice from the speakers) are left out.
#
# The group's floor (harness.haskap_agents.floor), as in the chat: the person first, then the
# guests they named, then the guests whose area it is about, which raise a hand (their
# tile says "Hand raised") instead of speaking and wait until Haskap gives them the floor, at most
# two guest replies per thing the person says unless they ask for more. The person's voice cuts
# off a guest writing its reply as well as one speaking, and a raised hand keeps waiting while
# they talk. Guests already in the conversation stay when the call ends; the ones that joined for
# the call leave with it ("Critic left · the call ended").
#
# The stage (see "the stage" below): Haskap is its only presenter. It shows one thing at a time
# (an item as the chat shows it, a slide deck, the blank board) and draws over it by anchors,
# with cue marks in its speech that move the stage as it talks; the person can page, stop,
# open it in the chat and draw. Guests only speak. Each share, deck and ink layer is recorded
# in the chat; showing only shows.
#
# Approvals and run changes by voice (harness.voice.call_actions): "approve it", "go on", "raise
# the limit to 7 dollars", "fix it", "merge it", "move tests to PC 2", "stop the run". Haskap
# says in one sentence what it is about to do ("I'll approve “Fix login” and open the pull
# request. Shall I?") and waits: only a clear yes does it, through the same server path as the
# card's button (so every control applies the same way); no leaves it; an unclear answer is
# asked again. The sentence also shows on the stage with Yes and No.
#
# Its words are in the person's language (harness.ui.words tr: Settings, Language): what it says
# aloud (the sentence before an action, "Shall I?", what was done, why not), its notices, the
# requests and their outcomes on the stage, the stage's own titles. The yes or no is heard in
# English or any of the call's other languages (call_actions.answer). The conversation's record
# keeps its own lines (shared, requests, their outcomes) in English, and Haskap's model is told
# the sentences in English.
#
# The engine (speak, hear, transcribe) is harness.voice.speech.LocalEngine (make_engine); the
# members' turns are Agents (planner and groupchat). Tests give stand-ins of both.

from __future__ import annotations

import collections
import contextlib
import re
import secrets
import threading
import time
from dataclasses import dataclass, field

from harness.runtime import language
from harness.ui.words import N_, known_saying, saying, saying_text, tr

# How long after a clip's own length a member still counts as speaking when the page did not
#   say it played it (seconds).
PLAY_SLACK = 1.5
# A heard utterance whose words are at least this share of a member's last sentences is that
#   member's own voice from the speakers.
ECHO_SHARE = 0.6
ECHO_SECONDS = 20.0
MAX_EVENTS = 600
MAX_CLIPS = 80
# How long a turn waits for the conversation while someone else speaks in it (a typed turn).
BUSY_WAIT = 900.0
# Smart Turn (semantic end-of-turn, harness.voice.speech): after the VAD hears a pause, the
# person's trailing speech is scored; a score at least SMART_TURN_THRESHOLD counts the pause as
# the end of the turn (commit it), a lower one keeps listening (the pause was mid-sentence) and
# joins what comes next, up to SMART_TURN_MAX_WAIT seconds, after which it is committed anyway.
# The default threshold; the engine's own (the pin's) wins when it has one. When the engine
# offers no end-of-turn score (Smart Turn not installed, or it failed), the call commits each
# VAD segment at once, exactly as before.
SMART_TURN_THRESHOLD = 0.5
SMART_TURN_MAX_WAIT = 4.0
# The most trailing speech held across pauses before it is committed (bytes of 16-bit PCM at
# 16 kHz): long enough for a few joined phrases, bounded so a run of pauses cannot grow it.
SMART_TURN_MAX_HELD = 30 * 16000 * 2

CALLS: dict[str, Call] = {}
_MU = threading.Lock()


# Returns: The engine a new call speaks, hears and transcribes with (the speech on this
#   computer). Errors: harness.voice.worker.WorkerError when it does not start.
def make_engine():
    from harness.voice import speech

    return speech.LocalEngine()


# Returns: The live call of conversation cid, or None.
def get(cid: str) -> Call | None:
    with _MU:
        c = CALLS.get(cid)
    return c if c is not None and not c.ended else None


# One member of the call: Haskap, a guest, or the person ("you").
@dataclass
class Member:
    id: str
    name: str
    kind: str
    voice: object = None
    state: str = "waiting"
    joined: float = field(default_factory=time.time)

    def row(self) -> dict:
        v = self.voice
        return {"id": self.id, "name": self.name, "kind": self.kind,
                "voice": getattr(v, "id", ""), "voice_name": getattr(v, "name", ""),
                "state": self.state, "initials": initials(self.name)}


# Returns: A name's initials for its tile (Reviewer: R; Red team: RT; at most two).
def initials(name: str) -> str:
    words = [w for w in re.split(r"\s+", str(name or "")) if w]
    return "".join(w[0].upper() for w in words[:2]) or "?"


# Returns: The words of a text, lower case (each Han or kana character one:
#   harness.voice.call_actions.words), in any of the call's languages.
def _words(text: str) -> list[str]:
    from harness.voice import call_actions

    return call_actions.words(text)


# The members' turns, through the conversation (harness.haskap_agents): Haskap's planner and
#   the guests, with the conversation's own root and opener (a host session's; tests give one).
class Agents:
    def __init__(self, root=None, opener=None):
        self.root, self.opener = root, opener

    def _wait(self, fn):
        from harness.haskap_agents.conversation import Busy

        end = time.monotonic() + BUSY_WAIT
        while True:
            try:
                return fn()
            except Busy:
                if time.monotonic() > end:
                    raise
                time.sleep(0.5)

    def conv(self, cid: str):
        from harness.haskap_agents.conversation import load
        from harness.haskap_agents.planner import Planner

        return load(Planner, cid, self.root)

    # Haskap's turn on what the person said or typed. Returns: the view.
    def say(self, cid: str, text: str, spoken: bool) -> dict:
        from harness.haskap_agents import planner

        return self._wait(lambda: planner.say(cid, text, spoken=spoken, root=self.root,
                                              opener=self.opener))

    # Haskap replies to the guests who just spoke. Returns: the view.
    def reply_to_guests(self, cid: str, names: list[str]) -> dict:
        from harness.haskap_agents import groupchat

        return self._wait(lambda: groupchat.reply_to_guests(cid, names, root=self.root,
                                                            opener=self.opener))

    def invite(self, cid: str, gid: str) -> None:
        from harness.haskap_agents import groupchat
        from harness.haskap_agents.conversation import AgentError

        try:
            groupchat.invite(cid, gid, root=self.root)
        except AgentError as exc:
            if "already here" not in str(exc):
                raise

    # Guest gid leaves the conversation (why: groupchat.LEFT, said on its quiet line).
    def dismiss(self, cid: str, gid: str, why: str = "removed") -> None:
        import contextlib

        from harness.haskap_agents import groupchat
        from harness.haskap_agents.conversation import AgentError

        with contextlib.suppress(AgentError):
            groupchat.dismiss(cid, gid, why=why, root=self.root)

    # Guest gid speaks once on text (a new session, as a mention's: the task, its plan, who is on
    #   what, and the facts the guest-memory setting gives guests). person: the person said text
    #   to it (it is recorded as their message); joined: it raised its hand (text landed in its
    #   area) and was given the floor. Its reply is written with the floor's stop
    #   (harness.haskap_agents.floor): the person's voice cuts it off.
    # Returns: the guest's card ({"stopped": True, ...} when it was cut off).
    def guest_speak(self, cid: str, gid: str, text: str, *, person: bool = False,
                    spoken: bool = False, joined: bool = False) -> dict:
        from harness.haskap_agents import floor, groupchat
        from harness.haskap_agents.conversation import Busy, _lock

        lock = _lock(cid)
        if not lock.acquire(timeout=BUSY_WAIT):
            raise Busy("Someone is speaking in this conversation; wait for them to finish.")
        fl = floor.of(cid)
        try:
            conv = self.conv(cid)
            row = next((x for x in conv.doc.get("guests") or [] if x["id"] == gid), None)
            if row is None:
                raise Busy(f"{gid} is not in the conversation")
            if person:
                conv.add("person", text, to=[gid], **({"spoken": True} if spoken else {}))
            cancel = fl.begin(gid)
            with conv.at_work():
                card = groupchat._speak(conv, row, text, self.opener,
                                        asked="person" if person else "haskap",
                                        cancelled=cancel.is_set, joined=joined,
                                        label=groupchat.JOIN_LABEL if joined else "")
                conv.save()
            return card
        finally:
            fl.end(gid)
            lock.release()

    # Returns: The guests of ``ids`` whose area ``text`` is about (in the order they
    #   joined): the ones that raise a hand.
    def in_area(self, cid: str, text: str, ids) -> list[str]:
        from harness.haskap_agents import floor

        conv = self.conv(cid)
        return [a for a in floor.area(conv, text, f"call:{secrets.token_hex(6)}") if a in ids]

    # Applies fn(conv) to the conversation and saves it, waiting up to wait seconds for a turn
    #   running in it; past that, it is applied anyway when force, else not at all.
    # Returns: Whether it was applied.
    def edit(self, cid: str, fn, *, wait: float = 30.0, force: bool = True) -> bool:
        from harness.haskap_agents.conversation import _lock

        lock = _lock(cid)
        got = lock.acquire(timeout=wait)
        if not got and not force:
            return False
        try:
            conv = self.conv(cid)
            fn(conv)
            conv.save()
        finally:
            if got:
                lock.release()
        return True

    # Closes the conversation's open session (its next turn opens one with the tools of now).
    def refresh_session(self, cid: str) -> None:
        from harness.haskap_agents.conversation import _LIVE, _lock

        live = _LIVE.get(cid)
        if live is None:
            return
        lock = _lock(cid)
        if lock.acquire(timeout=30):
            try:
                live.close()
            finally:
                lock.release()


class Call:
    def __init__(self, cid: str, *, engine, agents: Agents, state=None):
        self.cid, self.engine, self.agents, self.state = cid, engine, agents, state
        self.started = time.time()
        self.members: list[Member] = []
        self.muted = False
        self.ended = False
        self.events: list[dict] = []
        self.seq = 0
        self.stage: dict | None = None
        self.requests: dict[str, dict] = {}
        self.clips: collections.OrderedDict[int, tuple[int, bytes]] = collections.OrderedDict()
        self.clip_seq = 0
        self.played = 0
        self.talk: dict | None = None
        self.recent: collections.deque = collections.deque(maxlen=12)
        # Smart Turn's held trailing speech: the VAD segments of a turn not yet committed (the
        # last score said the pause was mid-sentence), when they began waiting, and whether a
        # commit-on-timeout job is already queued.
        self._held: bytes | None = None
        self._held_since: float = 0.0
        self._flush_pending: bool = False
        self.jobs: collections.deque = collections.deque()
        self.wake = threading.Condition()
        self.mu = threading.RLock()
        self.title = ""
        self.untitled = False
        self.guests_for_call: set[str] = set()
        # The floor on the call (harness.haskap_agents.floor): guests with a hand raised, in the
        #   order they raised it (they speak when Haskap gives them the floor), how many times the
        #   person's voice cut someone off, and each guest's last card.
        self.hands: list[str] = []
        self.cuts = 0
        self.cards: dict[str, dict] = {}
        # The speakers of voice sources other than the engine's local voices, opened once each
        #   (harness.voice.speech.VoiceSource).
        self.speakers: dict[str, object] = {}
        # The stage (Haskap is its only presenter): the slide of the deck shown; each ink layer
        #   by what it was drawn on ({key: {"elements", "png", "title", "saved"}}); the ink
        #   actions Haskap took in its turn now (its cap); lines for the chat that wait for the
        #   conversation to be free.
        self.slide = 1
        self.inks: dict[str, dict] = {}
        self.ink_used = 0
        self.later: list[tuple[str, dict]] = []
        # An action said by voice that waits for the person's yes (call_actions.pending), or
        #   None; "new" while Haskap's tool asked for it in the turn running now (said after it).
        self.pending: dict | None = None
        # Each question waiting for the person's yes (a pending action's id, a request's) ->
        #   its step in the conversation's activity (harness.haskap_agents.activity
        #   wait_for_yes), told how it ended when it is answered or dropped.
        self.asks: dict[str, str] = {}

    # ---------------------------------------------------------------- the record

    # Adds an event for the page. Returns: it.
    def emit(self, kind: str, **data) -> dict:
        with self.mu:
            self.seq += 1
            ev = {"seq": self.seq, "type": kind, "at": time.time(), **data}
            self.events.append(ev)
            del self.events[:-MAX_EVENTS]
        return ev

    def member(self, mid: str) -> Member | None:
        return next((m for m in self.members if m.id == mid), None)

    # Returns: What the page draws: the call (title, when it started, members, muted, the shared
    #   item, the actions waiting for the person, who speaks now, what the member whose turn runs
    #   is doing: "work", the conversation's running turn, harness.haskap_agents.activity running,
    #   brief unless work is "full") and its events after seq after.
    def view(self, after: int = 0, work: str = "") -> dict:
        from harness.haskap_agents import activity

        turn = None
        with contextlib.suppress(Exception):     # what is done is shown, never needed
            turn = activity.running(self.cid, brief=work != "full")
        marks = self._marks()
        with self.mu:
            talk = self.talk
            return {"call": {
                "id": self.cid, "title": self.title, "started": self.started,
                "members": [m.row() for m in self.members], "muted": self.muted, "marks": marks,
                "stage": self.stage, "ended": self.ended, "slide": self.slide,
                "key": self.ink_key(),
                "inks": {k: {"elements": v.get("elements") or []} for k, v in self.inks.items()},
                "requests": [r for r in self.requests.values() if r["state"] == "waiting"],
                "confirm": ({"id": self.pending["id"], "text": self.pending["say"],
                             "what": self.pending["what"]} if self.pending else None),
                "talk": {"member": talk["member"], "utterance": talk["id"]} if talk else None,
                "work": {"turn": turn, "now": round(time.time(), 3)}},
                "events": [e for e in self.events if e["seq"] > after], "seq": self.seq}

    # Returns: Each guest member's mark, as the chat draws it: {id: {"color", "avatar" (its
    #   picture's version, "" for none)}} (harness.haskap_agents.colors, .avatars); {} when they
    #   cannot be read.
    def _marks(self) -> dict:
        try:
            from harness.haskap_agents import avatars, colors

            palette = colors.all_colors()
            return {m.id: {"color": palette.get(m.id, ""), "avatar": avatars.version(m.id)}
                    for m in list(self.members) if m.kind == "guest"}
        except Exception:  # noqa: BLE001 - the tiles keep their letters
            return {}

    def _members_changed(self) -> None:
        self.emit("members", members=[m.row() for m in self.members])

    def _set_state(self, m: Member | None, st: str) -> None:
        if m is not None and m.state != st:
            m.state = st
            self._members_changed()

    # ---------------------------------------------------------------- starting and leaving

    # Starts the call: Haskap and the guests already in the conversation as members, each with a
    #   voice of its own; the person; a system line; the conversation's open session closed so
    #   its next turn has the call's tools.
    def begin(self) -> None:
        from harness.voice import speech

        conv = self.agents.conv(self.cid)
        doc = conv.doc
        self.title = str((doc.get("task") or {}).get("title") or doc.get("request") or
                         (tr("Voice call") if doc.get("started_on_call")
                          else tr("Call with Haskap")))[:120]
        # A call that started its conversation takes the first thing said as its title too.
        self.untitled = bool(doc.get("started_on_call")) and not doc.get("request")
        ids = ["haskap", *[g["id"] for g in doc.get("guests") or []]]
        names = {g["id"]: g["name"] for g in doc.get("guests") or []}
        voices = speech.assign(ids)
        self.members = [Member("haskap", "Haskap", "haskap", voices.get("haskap"))]
        for gid in ids[1:]:
            self.members.append(Member(gid, names.get(gid, gid), "guest", voices.get(gid)))
        self.members.append(Member("you", "You", "person", None, state="listening"))

        def note(c) -> None:
            c.doc["call"] = {"live": True, "started": self.started}
            c.add("system", "Voice call started", call="started",
                  say=saying("Voice call started"))

        self.agents.edit(self.cid, note)
        self.agents.refresh_session(self.cid)
        self._members_changed()
        threading.Thread(target=self._loop, name=f"call-{self.cid}", daemon=True).start()

    # Ends the call: stops whoever speaks and the queue, the engine, the guests who joined for the
    #   call leave the conversation, and a system line says how long it lasted.
    def leave(self) -> None:
        with self.mu:
            if self.ended:
                return
        with contextlib.suppress(Exception):   # the ink drawn so far goes into the chat
            self.save_ink()
        with self.mu:
            self.ended = True
            if self.talk is not None:
                self.talk["cancel"].set()
        with self.wake:
            self.jobs.clear()
            self.wake.notify_all()
        for aid in list(self.asks.values()):
            self._answered(aid, "stopped", tr("the call ended"))
        self.asks.clear()
        with contextlib.suppress(Exception):   # leaving never fails
            self.engine.close()
        for sp in self.speakers.values():
            with contextlib.suppress(Exception):
                sp.close()
        for m in list(self.members):
            # The guests who joined for the call leave with it; the ones already in the
            # conversation stay (agents stay until they leave).
            if m.kind == "guest" and m.id in self.guests_for_call:
                self.agents.dismiss(self.cid, m.id, "call")
        minutes = max(1, round((time.time() - self.started) / 60))

        def note(c) -> None:
            c.doc["call"] = {"live": False, "started": self.started, "ended": time.time()}
            c.add("system", f"Voice call ended · {minutes} min", call="ended",
                  say=saying("Voice call ended · {minutes} min", minutes=minutes))

        with contextlib.suppress(Exception):   # the call ends even if it cannot be recorded
            self.agents.edit(self.cid, note)
            self.agents.refresh_session(self.cid)
        self.emit("ended")
        with _MU:
            if CALLS.get(self.cid) is self:
                CALLS.pop(self.cid, None)

    # ---------------------------------------------------------------- the queue

    def _put(self, job: tuple) -> None:
        with self.wake:
            self.jobs.append(job)
            self.wake.notify_all()

    def _loop(self) -> None:
        while True:
            with self.wake:
                while not self.jobs and not self.ended:
                    self.wake.wait(0.5)
                    if self.later:
                        break
                if self.ended:
                    return
                job = self.jobs.popleft() if self.jobs else ("later",)
            self._flush()
            try:
                if job[0] == "later":
                    continue
                if job[0] == "heard":
                    self._heard(job[1])
                elif job[0] == "flush_turn":
                    self._flush_held()
                elif job[0] == "confirm":
                    self._confirmed(job[1], job[2])
                elif job[0] == "text":
                    self.route(job[1], spoken=job[2])
            except Exception as exc:  # noqa: BLE001 - said on the call, never lost
                self.emit("notice", text=tr("Something went wrong: {error}",
                                            error=str(exc)[:300]))
                for m in self.members:
                    if m.kind != "person":
                        m.state = "waiting"
                self._members_changed()

    # ---------------------------------------------------------------- hearing the person

    # The page's microphone, a short piece of 16-bit PCM at 16 kHz; playing is the clip it plays
    #   now (0: none), played the last clip it finished.
    # Returns: {"speech": the person talks now, "barge": a member was stopped by it}.
    def hear(self, pcm: bytes, playing: int = 0, played: int = 0) -> dict:
        if played:
            self.played = max(self.played, int(played))
        if self.ended or self.muted or not pcm:
            return {"speech": False, "barge": False}
        got = self.engine.hear(pcm)
        barge = False
        you = self.member("you")
        if got.get("speech"):
            barge = self.barge()
            self._set_state(you, "speaking")
        elif you is not None and you.state == "speaking":
            self._set_state(you, "listening")
        for seg in got.get("segments") or []:
            self._put(("heard", seg))
        self._maybe_flush_held()
        return {"speech": bool(got.get("speech")), "barge": barge}

    # Commits a turn held by Smart Turn once it has waited longer than SMART_TURN_MAX_WAIT (the
    # person paused mid-sentence but did not go on): queues the commit on the call's own thread,
    # once.
    def _maybe_flush_held(self) -> None:
        with self.mu:
            if (self._held is None or not self._held_since or self._flush_pending
                    or time.monotonic() - self._held_since <= SMART_TURN_MAX_WAIT):
                return
            self._flush_pending = True
        self._put(("flush_turn",))

    # Stops the member speaking now, because the person started talking: its words not yet
    #   played, and a guest's reply still being written (the floor's stop,
    #   harness.haskap_agents.floor). Raised hands stay up and wait for the floor.
    # Returns: Whether one was stopped.
    def barge(self) -> bool:
        if self.muted:
            return False
        writing = self._cut_writing()
        with self.mu:
            talk = self.talk
            if talk is None or talk["cancel"].is_set():
                if writing:
                    self.cuts += 1
                return writing
            self.cuts += 1
            talk["cancel"].set()
            m = self.member(talk["member"])
            name = m.name if m else tr("they{#someone who was speaking on the call}")
            drop = list(talk["clips"])
        self.emit("barge", member=talk["member"], name=name, utterance=talk["id"], clips=drop,
                  text=tr("You started talking, so {name} stopped", name=name))
        return True

    # A guest writing its reply now (it has the floor, not yet speaking) stops: the person
    #   started talking. Returns: whether one was stopped.
    def _cut_writing(self) -> bool:
        from harness.haskap_agents import floor

        fl = floor.of(self.cid)
        with fl.mu:
            gid = fl.speaker
            if not gid or gid == floor.HASKAP or fl.cancel.is_set():
                return False
            fl.cancel.set()
        m = self.member(gid)
        name = m.name if m else gid
        self.emit("barge", member=gid, name=name, utterance="", clips=[],
                  text=tr("You started talking, so {name} stopped", name=name))
        return True

    # A VAD segment (what the person said up to a pause). Smart Turn decides whether the pause is
    #   the end of the turn: a score at least the threshold commits it (transcribe and route); a
    #   lower one holds it and joins what comes next, until the next segment scores high enough or
    #   the hold times out (_maybe_flush_held). When the engine offers no end-of-turn score (Smart
    #   Turn not installed or it failed), the segment is committed at once, as before.
    def _heard(self, pcm: bytes) -> None:
        fn = getattr(self.engine, "endofturn", None)
        if fn is None:
            self._commit(pcm)
            return
        with self.mu:
            buf = (self._held or b"") + pcm
            buf = buf[-SMART_TURN_MAX_HELD:]
        prob = None
        try:
            prob = fn(buf)
        except Exception:  # noqa: BLE001 - a failed end-of-turn check falls back to the VAD
            prob = None
        threshold = float(getattr(self.engine, "turn_threshold", SMART_TURN_THRESHOLD))
        if prob is None or prob >= threshold:
            with self.mu:
                self._held = None
                self._held_since = 0.0
                self._flush_pending = False
            self._commit(buf)
            return
        # Mid-sentence pause: keep listening, join what comes next.
        with self.mu:
            self._held = buf
            if not self._held_since:
                self._held_since = time.monotonic()
        self.emit("listening", prob=round(float(prob), 3))

    # Transcribes pcm and routes it as what the person said (nothing for silence or an echo of a
    #   member's own voice).
    def _commit(self, pcm: bytes) -> None:
        text = self.engine.transcribe(pcm).strip()
        if not text or self._echo(text):
            return
        self.route(text, spoken=True)

    # Commits the turn Smart Turn has been holding (it timed out waiting for more).
    def _flush_held(self) -> None:
        with self.mu:
            buf = self._held
            self._held = None
            self._held_since = 0.0
            self._flush_pending = False
        if buf:
            self._commit(buf)

    # Returns: Whether text is only what members said in the last ECHO_SECONDS (their voices
    #   from the speakers).
    def _echo(self, text: str) -> bool:
        heard = _words(text)
        if len(heard) < 2:
            return False
        now = time.monotonic()
        said = set()
        for at, words in self.recent:
            if now - at < ECHO_SECONDS:
                said.update(words)
        return bool(said) and sum(w in said for w in heard) / len(heard) >= ECHO_SHARE

    # What the person typed in the call's chat: worked through like what they say.
    def typed(self, text: str) -> None:
        text = str(text or "").strip()
        if text:
            self._put(("text", text, False))

    def set_muted(self, on: bool) -> None:
        self.muted = bool(on)
        you = self.member("you")
        self._set_state(you, "muted" if on else "listening")
        if on:
            with self.mu:                          # drop any half-heard turn Smart Turn held
                self._held = None
                self._held_since = 0.0
            with contextlib.suppress(Exception):   # muting never fails
                self.engine.reset()

    # ---------------------------------------------------------------- whose turn

    # Returns: The guests text invites ("invite the Reviewer", "bring in the Critic") and the
    #   members it removes ("remove the Critic", "dismiss the Red team"), as guest ids.
    def commands(self, text: str) -> tuple[list[str], list[str]]:
        from harness.catalog import agent_trash
        from harness.haskap_agents import handles

        low = " " + re.sub(r"[^\w\s-]", " ", text.lower()) + " "
        invite, remove = [], []
        for g in agent_trash.guests():
            for name in {g.name.lower(), g.id.replace("-", " "), g.id, handles.of(g.id)}:
                n = re.escape(name)
                if re.search(r"\b(?:invite|bring in|add|call in|get)\s+(?:the\s+|our\s+)?"
                             + n + r"\b", low) and g.id not in invite \
                        and self.member(g.id) is None:
                    invite.append(g.id)
                if re.search(r"\b(?:remove|dismiss|drop|kick out|let go of)\s+(?:the\s+)?"
                             + n + r"\b", low) and g.id not in remove \
                        and self.member(g.id) is not None:
                    remove.append(g.id)
        return invite, remove

    # Returns: The guests on the call text speaks to: one named at its start ("Critic, ...",
    #   "Hey Reviewer ...") or @mentioned; with @all (typed in the call's chat), every other one too.
    def addressed(self, text: str) -> list[str]:
        from harness.haskap_agents import groupchat, handles

        low = str(text or "").lower()
        called = handles.called({"guests": [{"id": m.id, "name": m.name} for m in self.members
                                            if m.kind == "guest"]}, str(text or ""))
        out = []
        for m in self.members:
            if m.kind != "guest":
                continue
            names = {m.name.lower(), m.id.replace("-", " "), handles.of(m.id) or m.id}
            start = any(re.match(r"^\W*(?:(?:hey|ok|okay|so|and|now)\W+)?(?:the\s+)?"
                                 + re.escape(n) + r"\b", low) for n in names)
            if (start or m.id in called) and m.id not in out:
                out.append(m.id)
        guests = [m for m in self.members if m.kind == "guest"]
        if groupchat.to_everyone({"guests": [{"id": m.id, "name": m.name} for m in guests]}, text):
            out += [m.id for m in guests if m.id not in out]
        return out

    # What the person said or typed: invites and removals it asks for, else the guests it speaks
    #   to, else Haskap's turn. Haskap's floor control holds as in the chat
    #   (harness.haskap_agents.floor): the person, then the guests they named, then the guests
    #   whose topic it is about, which raise a hand instead of speaking and wait until Haskap gives
    #   them the floor (at most REPLY_CAP guest replies in all unless the person asks for more);
    #   Haskap then replies to them. The person's voice cuts anyone off (barge), and a raised hand
    #   keeps waiting while they speak.
    def route(self, text: str, spoken: bool) -> None:
        from harness.haskap_agents import floor

        cuts = self.cuts
        if self.untitled:
            self.untitled = False
            self.title = text[:120]
        if spoken:
            self.emit("caption", member="you", name="You", text=text)
        if self.voice_action(text, spoken):
            return
        invite, remove = self.commands(text)
        if invite or remove:
            self.agents.edit(self.cid, lambda c: c.add(
                "person", text, **({"spoken": True} if spoken else {})))
            self.emit("chat")
            for gid in remove:
                self.remove(gid, "told")
            spoke = []
            for gid in invite:
                if self.invite(gid) and self.guest_turn(gid, text):
                    spoke.append(self.member(gid).name)
            if spoke:
                self.haskap_replies(spoke)
            return
        to = self.addressed(text)
        on = [m.id for m in self.members if m.kind == "guest" and m.id not in to]
        for gid in self.agents.in_area(self.cid, text, on):
            self.raise_hand(gid)
        more = floor.asks_for_more(text, len(to))
        room = None if more else max(0, floor.REPLY_CAP - len(to))
        if to:
            spoke = []
            for i, gid in enumerate(to):
                if self.guest_turn(gid, text, person=i == 0, spoken=spoken):
                    spoke.append(self.member(gid).name)
            if self.cuts == cuts:
                spoke += [n for n in self.give_floor(text, cuts, room) if n not in spoke]
            if spoke and self.cuts == cuts:
                self.haskap_replies(spoke)
            return
        self.haskap_turn(text, spoken)
        worried = self.give_floor(text, cuts, room)
        if worried and self.cuts == cuts:
            self.haskap_replies(worried)

    # Guest gid raises a hand (its tile says so); it waits for the floor.
    def raise_hand(self, gid: str) -> None:
        from harness.haskap_agents import floor

        m = self.member(gid)
        if m is None or gid in self.hands:
            return
        self.hands.append(gid)
        floor.of(self.cid).raise_hand(gid)
        self._set_state(m, "hand")

    def _lower_hand(self, gid: str) -> None:
        from harness.haskap_agents import floor

        if gid in self.hands:
            self.hands.remove(gid)
        floor.of(self.cid).lower_hand(gid)
        m = self.member(gid)
        if m is not None and m.state == "hand":
            self._set_state(m, "waiting")

    # Haskap gives the floor to the raised hands in order, at most ``room`` of them (None: all),
    #   on what the person said (``text``); none while the person has spoken again since
    #   (``cuts``: they cut someone off, or said more that waits in the queue): the hands stay up.
    # Returns: The names of the ones that spoke with concerns (Haskap answers them).
    def give_floor(self, text: str, cuts: int, room: int | None) -> list[str]:
        worried = []
        given = 0
        for gid in list(self.hands):
            if self.ended or self.cuts != cuts or self.jobs:
                break
            if room is not None and given >= room:
                self._lower_hand(gid)          # its point waits for the next turn of the talk
                continue
            self._lower_hand(gid)
            m = self.member(gid)
            if m is None:
                continue
            given += 1
            if self.guest_turn(gid, text, joined=True) and \
                    self.cards.get(gid, {}).get("verdict") in ("concerns", "disagree"):
                worried.append(m.name)
        return worried

    # Haskap's turn on text, said aloud; then the guests it invited join and speak.
    def haskap_turn(self, text: str, spoken: bool) -> None:
        m = self.member("haskap")
        before = self._count()
        self.ink_used = 0                    # Haskap's ink cap is per turn
        self._set_state(m, "thinking")
        try:
            self.agents.say(self.cid, text, spoken)
        finally:
            self._set_state(m, "waiting")
        self._say_new(m, before, "planner")
        self._ask_new()
        self.follow_invites()

    # Haskap replies to the guests names who just spoke, said aloud.
    def haskap_replies(self, names: list[str]) -> None:
        m = self.member("haskap")
        before = self._count()
        self.ink_used = 0
        self._set_state(m, "thinking")
        try:
            self.agents.reply_to_guests(self.cid, names)
        finally:
            self._set_state(m, "waiting")
        self._say_new(m, before, "planner")
        self._ask_new()
        self.follow_invites()

    # Guest gid speaks once on text, said aloud (joined: it had raised its hand and was given
    #   the floor). The person's voice cuts it off, while it writes or while it speaks.
    # Returns: whether it answered.
    def guest_turn(self, gid: str, text: str, *, person: bool = False,
                   spoken: bool = False, joined: bool = False) -> bool:
        m = self.member(gid)
        if m is None:
            return False
        before = self._count()
        self._set_state(m, "thinking")
        try:
            card = self.agents.guest_speak(self.cid, gid, text, person=person, spoken=spoken,
                                           joined=joined)
        finally:
            self._set_state(m, "waiting")
        self.cards[gid] = card
        if card.get("stopped"):
            return False                   # cut off while it wrote: nothing of it is said
        if not self._say_new(m, before, "guest", guest=gid):
            # It gave a verdict and no words: its summary is said.
            self.speak(m, str(card.get("summary") or ""))
        return not card.get("failed")

    # The guests invited in the last turn (Haskap's invite_guest, a guest's invite_member) join
    #   the call and speak once each; then Haskap replies to them.
    def follow_invites(self) -> None:
        got: list = []

        def take(c) -> None:
            got.extend(c.doc.get("invites") or [])
            c.doc["invites"] = []

        self.agents.edit(self.cid, take)
        spoke = []
        for i in got:
            gid = str(i.get("guest") or "")
            if self.ended or not self.invite(gid):
                continue
            if self.guest_turn(gid, str(i.get("why") or "") or "Check the plan."):
                spoke.append(self.member(gid).name)
        if spoke and not self.ended:
            self.haskap_replies(spoke)

    def _count(self) -> int:
        return len(self.agents.conv(self.cid).doc.get("messages") or [])

    # Marks the messages of who added since message number before as spoken with m's voice and
    #   says them. Returns: whether there was one to say.
    def _say_new(self, m: Member, before: int, who: str, guest: str = "") -> bool:
        from harness.voice import stage

        texts: list[str] = []
        vname = getattr(m.voice, "name", "")

        def mark(c) -> None:
            for msg in (c.doc.get("messages") or [])[before:]:
                if msg.get("who") == who and (not guest or msg.get("guest") == guest) \
                        and not msg.get("stop") and str(msg.get("text") or "").strip():
                    msg["spoken"] = True
                    if vname:
                        msg["voice"] = vname
                    # Said with its cue marks (they move the stage); kept without them.
                    texts.append(str(msg["text"]))
                    if stage.has_mark(msg["text"]):
                        msg["text"] = stage.strip_cues(msg["text"])
                elif msg.get("who") == "haskap" and msg.get("stop"):
                    self.emit("notice", text=str(msg.get("text") or "")[:400])

        self.agents.edit(self.cid, mark)
        self.emit("chat")
        for t in texts:
            self.speak(m, t)
        return bool(texts)

    # ---------------------------------------------------------------- actions said by voice

    # The person's words on the call as a message of the chat (spoken, or typed in its chat).
    def _person_says(self, text: str, spoken: bool) -> None:
        self.agents.edit(self.cid, lambda c: c.add(
            "person", text, **({"spoken": True} if spoken else {})))
        self.emit("chat")

    # Haskap says text aloud, kept in the chat as its message (spoken, with its voice).
    def haskap_say(self, text: str) -> None:
        m = self.member("haskap")
        vname = getattr(getattr(m, "voice", None), "name", "")
        self.agents.edit(self.cid, lambda c: c.add(
            "planner", text, spoken=True, **({"voice": vname} if vname else {})))
        self.emit("chat")
        self.speak(m, text)

    # What the person said or typed, when it answers an action waiting for their yes or says
    #   one (harness.voice.call_actions): yes does it through the button's own path, no leaves
    #   it, an unclear short answer is asked again; a new action is said back in one sentence
    #   and waits. Returns: whether text was that (else it goes on as talk).
    def voice_action(self, text: str, spoken: bool) -> bool:
        from harness.voice import call_actions as ca

        with self.mu:
            p = self.pending
            stale = p is not None and time.time() - p["at"] > ca.PENDING_SECONDS
            if stale:
                self.pending = None
        if stale:
            self._answered(self.asks.pop(p["id"], ""), "stopped", tr("not answered in time"))
            p = None
        if p is not None:
            said = ca.answer(text)
            if said:
                self._person_says(text, spoken)
                self._settle(p, said == "yes")
                return True
            intent = ca.parse(text)
            if intent is None and ca.word_count(text) <= ca.UNCLEAR_WORDS:
                self._person_says(text, spoken)
                with self.mu:
                    p["asked"] += 1
                self.haskap_say(ca.join(tr("Sorry, I didn't catch a yes or a no."), p["say"]))
                return True
            with self.mu:
                if self.pending is p:
                    self.pending = None
            self._answered(self.asks.pop(p["id"], ""), "stopped", tr("not answered"))
            self.emit("confirm", confirm=None)
            if intent is None:
                self.emit("notice", text=p.get("undone") or tr(
                    "Nothing was done. Say it again when you want it."))
                return False
        intent = ca.parse(text)
        if intent is None:
            return False
        planned = ca.plan(self, intent)
        if not planned["ok"] and intent.get("soft"):
            return False          # "go on" with nothing to go on: talk ("go on, explain")
        self._person_says(text, spoken)
        self._propose(planned, speak=True)
        return True

    # Haskap says back what intent (call_actions.parse's) would do, and it waits for the
    #   person's yes; or says why it cannot be done now. doc: the conversation's record (a turn
    #   writing it now passes its own); speak False from Haskap's tool (said after its turn).
    # Returns: call_actions.plan's answer.
    def ask_to_do(self, intent: dict, *, doc: dict | None = None, speak: bool = True) -> dict:
        from harness.voice import call_actions as ca

        return self._propose(ca.plan(self, intent, doc), speak=speak)

    # Keeps planned (call_actions.plan's) waiting for the person's yes when it can be done, and
    #   says it (speak) or leaves it to be said after the turn. Returns: planned.
    def _propose(self, planned: dict, *, speak: bool) -> dict:
        from harness.voice import call_actions as ca

        if planned["ok"]:
            p = ca.pending(planned)
            p["new"] = not speak
            with self.mu:
                old, self.pending = self.pending, p
            if old is not None:
                self._answered(self.asks.pop(old["id"], ""), "stopped", tr("asked again"))
            self.asks[p["id"]] = self._waits(p["what"])
            self.emit("confirm", confirm={"id": p["id"], "text": p["say"], "what": p["what"]})
        if speak:
            self.haskap_say(planned["say"])
        return planned

    # Says the sentence Haskap's tool asked for in the turn just ended.
    def _ask_new(self) -> None:
        with self.mu:
            p = self.pending
            if p is None or not p.get("new"):
                return
            p["new"] = False
        self.haskap_say(p["say"])

    # The person answered pending action p: yes takes it (call_actions.execute), no leaves it.
    def _settle(self, p: dict, yes: bool) -> None:
        from harness.voice import call_actions as ca

        with self.mu:
            if self.pending is not p:
                return
            self.pending = None
        self.emit("confirm", confirm=None)
        aid = self.asks.pop(p["id"], "")
        if not yes:
            self._answered(aid, "done", tr("you said no"))
            self.haskap_say(tr("Okay, I won't."))
            return
        ok, words = ca.execute(self, p["do"])
        if ok:
            self._answered(aid, "done", tr("you said yes"))
        else:
            self._answered(aid, "failed", tr("you said yes"), why=words)
        self.emit("acted", ok=ok, text=words, route=str(p["do"].get("route") or ""))
        self.haskap_say(words)

    # Returns: The conversation's activity step that waits for the person's yes to what (a few
    #   words): the tool call under way in this thread (ask_to_do, ask_person) marked waiting,
    #   or, for an action the person said (no tool call), a step of Haskap's recorded for it.
    #   "" when it cannot be recorded (recording never stops the call).
    def _waits(self, what: str) -> str:
        from harness.haskap_agents import activity

        try:
            aid = activity.wait_for_yes(what, self.cid)
            if aid:
                return aid
            rec = activity.Recorder(self.cid, self.agents.root, "haskap", "Haskap")
            a = rec.start("ask_to_do", {})
            aid = activity.wait_for_yes(what, self.cid)
            rec.finish(a, "", False)
            return aid
        except Exception:  # noqa: BLE001 - recording never stops the call
            return ""

    # Tells the activity how its waiting step aid ended (activity.answered); never fails.
    @staticmethod
    def _answered(aid: str, state: str, meta: str = "", why: str = "") -> None:
        if not aid:
            return
        from harness.haskap_agents import activity

        with contextlib.suppress(Exception):
            activity.answered(aid, state, meta, why)

    # The person pressed Yes or No on the stage for pending action pid. Returns: whether it is
    #   the one waiting (it is answered on the call's own thread, in turn).
    def confirm(self, pid: str, yes: bool) -> bool:
        with self.mu:
            if self.pending is None or self.pending["id"] != str(pid or ""):
                return False
        self._put(("confirm", str(pid), bool(yes)))
        return True

    def _confirmed(self, pid: str, yes: bool) -> None:
        with self.mu:
            p = self.pending
        if p is None or p["id"] != pid:
            return
        self._person_says(tr("Yes") if yes else tr("No"), False)
        self._settle(p, yes)

    # ---------------------------------------------------------------- speaking

    # Returns: What says m's words: the engine for a local voice; for another source's voice
    #   (harness.voice.speech.SOURCES) its speaker, opened once for the call. A source that
    #   cannot be used now gives m the first local voice no member has, said on the call.
    def speaker_for(self, m: Member):
        from harness.voice import speech

        src = getattr(m.voice, "source", speech.LOCAL)
        if src == speech.LOCAL:
            return self.engine
        if src in self.speakers:
            return self.speakers[src]
        source = speech.SOURCES.get(src)
        # (A source's refusal may be kept with its saying: said here in the person's language.)
        why = (tr("it is not available here") if source is None
               else language.shown(source.refusal()))
        if not why:
            try:
                self.speakers[src] = source.open()
                return self.speakers[src]
            except Exception as exc:  # noqa: BLE001 - said on the call, a local voice speaks
                why = str(exc)[:200]
        used = {getattr(x.voice, "id", "") for x in self.members if x is not m}
        local = next((v for v in speech.voices() if v.id not in used), None)
        self.emit("notice", text=tr("{name}'s voice ({voice}) cannot be used: {why}. {name} "
                                    "speaks with {other} instead.", name=m.name,
                                    voice=getattr(m.voice, "name", ""), why=why,
                                    other=getattr(local, "name", "") or tr("a local voice")))
        m.voice = local
        self._members_changed()
        return self.engine

    # m says text aloud: each sentence's clip offered to the page as it is made; returns once
    #   the page played the last one (or their length passed), or the person talked over it.
    #   Haskap's cue marks (harness.voice.stage.split_cues) are not said: each part's cues go
    #   with its first clip, and fire when the page starts playing it; cues after the last
    #   words fire when the clip before them ends. Talking over it drops the clips not yet
    #   played, and their cues with them.
    def speak(self, m: Member | None, text: str) -> None:
        from harness.voice import speakable, stage

        if m is None or m.voice is None or not str(text or "").strip() or self.ended:
            return
        cancel = threading.Event()
        talk = {"id": secrets.token_hex(4), "member": m.id, "cancel": cancel, "clips": [],
                "seconds": 0.0, "first": None}
        with self.mu:
            self.talk = talk
        self._set_state(m, "speaking")
        try:
            for cues, words in stage.split_cues(text):
                if cancel.is_set() or self.ended:
                    break
                cues = self._cues(cues, m)
                if not speakable.prepare(words):
                    if cues:
                        self.emit("cue", member=m.id, utterance=talk["id"], cues=cues,
                                  after=talk["clips"][-1] if talk["clips"] else 0)
                    continue
                for shown, rate, pcm in self.speaker_for(m).say(words, m.voice, cancel):
                    if cancel.is_set() or self.ended:
                        break
                    self._offer(m, talk, shown, rate, pcm, cues)
                    cues = []
        except Exception as exc:  # noqa: BLE001 - a voice that fails is said, the call goes on
            self.emit("notice", text=tr("{name} could not speak: {error}", name=m.name,
                                        error=str(exc)[:300]))
            for shown, _said in speakable.prepare(stage.strip_cues(text)):
                self.emit("caption", member=m.id, name=m.name, text=shown)
        self._played(m, talk, cancel)

    # Keeps one clip of m's turn talk and offers it to the page, with the cues that fire when it
    #   starts.
    def _offer(self, m: Member, talk: dict, shown: str, rate: int, pcm: bytes,
               cues: list[dict]) -> None:
        with self.mu:
            self.clip_seq += 1
            cid = self.clip_seq
            self.clips[cid] = (rate, pcm)
            while len(self.clips) > MAX_CLIPS:
                self.clips.popitem(last=False)
            secs = len(pcm) / 2 / max(1, rate)
            talk["clips"].append(cid)
            talk["seconds"] += secs
            if talk["first"] is None:
                talk["first"] = time.monotonic()
        self.recent.append((time.monotonic(), set(_words(shown))))
        self.emit("clip", id=cid, member=m.id, name=m.name, text=shown, seconds=round(secs, 3),
                  utterance=talk["id"], **({"cues": cues} if cues else {}))

    # Waits for the page to play what m said (or the person to talk over it), then m waits.
    def _played(self, m: Member, talk: dict, cancel) -> None:
        # Waits for the page to play what was made.
        while not cancel.is_set() and not self.ended and talk["clips"]:
            if self.played >= talk["clips"][-1]:
                break
            if time.monotonic() > (talk["first"] or 0) + talk["seconds"] + PLAY_SLACK:
                break
            time.sleep(0.05)
        with self.mu:
            if self.talk is talk:
                self.talk = None
        self._set_state(m, "waiting")
        self.emit("done", member=m.id, utterance=talk["id"], stopped=cancel.is_set())

    # Returns: (rate, 16-bit PCM) of clip n, or None when it is gone.
    def clip(self, n: int) -> tuple[int, bytes] | None:
        with self.mu:
            return self.clips.get(int(n))

    # ---------------------------------------------------------------- members

    # Guest gid joins the call (and the conversation) with a voice no member has.
    # Returns: whether it is on the call now.
    def invite(self, gid: str) -> bool:
        from harness.catalog import agent_trash
        from harness.haskap_agents import groupchat
        from harness.voice import speech

        g = groupchat.find(gid)
        if g is None or agent_trash.guest_removed(g.id):
            self.emit("notice", text=tr("There is no {name} to invite.", name=gid))
            return False
        if self.member(g.id) is not None:
            return True
        try:
            self.agents.invite(self.cid, g.id)
        except Exception as exc:  # noqa: BLE001 - said on the call
            self.emit("notice", text=tr("{name} could not join: {error}", name=g.name,
                                        error=str(exc)[:200]))
            return False
        with self.mu:
            taken = {m.id: getattr(m.voice, "id", "") for m in self.members if m.voice}
            voices = speech.assign([*[m.id for m in self.members if m.kind != "person"], g.id],
                                   taken)
            mem = Member(g.id, g.name, "guest", voices.get(g.id))
            self.members.insert(len(self.members) - 1, mem)
            self.guests_for_call.add(g.id)
        self._members_changed()
        self.emit("joined", member=g.id, name=g.name)
        self.emit("chat")
        return True

    # Guest gid leaves the call (and the conversation). Returns: whether it was on the call.
    #   why: how its quiet line says it left (groupchat.LEFT: "removed" by the page's Remove,
    #   "told" when the person said so).
    def remove(self, gid: str, why: str = "removed") -> bool:
        m = self.member(gid)
        if m is None or m.kind != "guest":
            return False
        with self.mu:
            if self.talk is not None and self.talk["member"] == gid:
                self.talk["cancel"].set()
            self.members = [x for x in self.members if x.id != gid]
        if gid in self.hands:
            self.hands.remove(gid)
        self.agents.dismiss(self.cid, gid, why)
        self._members_changed()
        self.emit("left", member=gid, name=m.name)
        self.emit("chat")
        return True

    # ---------------------------------------------------------------- the stage
    #
    # Haskap is the stage's only presenter: it alone changes what is shown (an item of the
    # conversation as the chat shows it, a slide deck, the blank board, nothing) and draws on the
    # ink layer over it; the person can page, stop, open it in the chat and draw. Guests only
    # speak: one that wants something shown asks Haskap out loud. Showing does nothing else: what
    # an item does still takes the conversation's own approval. One thing is shown at a time; its
    # ink is kept with it (each slide of a deck its own), so coming back to it brings its ink
    # back. Each share, deck and ink layer is recorded in the chat.

    # Writes a line of the chat: in conv (a turn writing the conversation now), else when the
    #   conversation is free (at once when it is, else after the turn running in it).
    def note(self, text: str, conv=None, **extra) -> None:
        if conv is not None:
            conv.add("system", text, **extra)
            self.emit("chat")
            return
        if not self.agents.edit(self.cid, lambda c: c.add("system", text, **extra), wait=0.2,
                                force=False):
            with self.mu:
                self.later.append((text, extra))
            with self.wake:
                self.wake.notify_all()
            return
        self.emit("chat")

    # Writes the lines that waited for the conversation.
    def _flush(self) -> None:
        with self.mu:
            lines, self.later = self.later, []
        if not lines:
            return

        def add(c) -> None:
            for text, extra in lines:
                c.add("system", text, **extra)

        if self.agents.edit(self.cid, add, wait=5.0, force=False):
            self.emit("chat")
        else:
            with self.mu:
                self.later[:0] = lines

    # Returns: The key of the ink layer over what is shown now: the item ("plan", "run:<id>",
    #   "graph:<run>", "pr:<run>", "deliverable:<run>.<its hash>", ...), a deck's slide
    #   ("deck:<id>:<n>"), or "board" when nothing is shown.
    def ink_key(self, st: dict | None = None, slide: int | None = None) -> str:
        st = self.stage if st is None else st
        if not st or st.get("kind") == "board":
            return "board"
        if st.get("kind") == "deck":
            return f"deck:{st.get('deck')}:{slide if slide is not None else self.slide}"
        ref = st.get("ref") or st.get("run_id") or st.get("file") or st.get("answer") or ""
        return st["kind"] + (f":{ref}" if ref else "")

    # Haskap shows item (what the chat would show as a card; None for nothing). conv: the
    #   conversation its turn writes. Returns: what is shown.
    def share(self, item: dict | None, by: str = "Haskap", conv=None) -> dict | None:
        self.save_ink(conv)
        if item is None:
            with self.mu:
                was, self.stage = self.stage, None
            if was is not None:
                what = was.get("title_en") or was.get("title") or "it"
                self.note(f"{by} stopped showing {what}", conv,
                          say=saying("You stopped showing {what}", what=what) if by == "You"
                          else saying("{name} stopped showing {what}", name=by, what=what))
            self.emit("stage", stage=None, key=self.ink_key())
            return None
        shown = {**item, "by": by, "at": time.time(), "share": secrets.token_hex(5)}
        with self.mu:
            self.stage = shown
            self.slide = 1
        # (The chat's record says it in English: title_en, when the stage shows a translation.)
        what = shown.get("title_en") or shown.get("title") or "something"
        self.note(f"{by} shared {what}", conv, shared=shown,
                  say=saying("You shared {what}", what=what) if by == "You"
                  else saying("{name} shared {what}", name=by, what=what))
        self.emit("stage", stage=shown, key=self.ink_key())
        return shown

    # The person stops what is shown (the blank board is left, with its own ink).
    def stop_share(self) -> None:
        with self.mu:
            st = self.stage
        if st is None:
            return
        self.save_ink()
        with self.mu:
            self.stage = None
        if st.get("by") != "You":
            self.note(f"You stopped {st.get('by')}'s share",
                      say=saying("You stopped {name}'s share", name=st.get("by") or ""))
        else:
            self.note("You stopped sharing", say=saying("You stopped sharing"))
        self.emit("stage", stage=None, key=self.ink_key())

    # Haskap presents a deck: its Markdown outline (harness.voice.stage.deck), shown from its
    #   first slide and kept in the chat as a card (its Markdown, to present again).
    # Errors: harness.voice.stage.StageError.
    def present(self, markdown: str, conv=None) -> dict:
        from harness.voice import stage

        d = stage.deck(markdown)
        did = secrets.token_hex(5)
        card = {"id": did, "title": d["title"], "markdown": d["markdown"],
                "slides": len(d["slides"]), "by": "Haskap", "at": time.time()}
        self.note(f"Haskap presented a deck: {d['title']} ({len(d['slides'])} slides)", conv,
                  deck=card, say=saying("Haskap presented a deck: {title} ({n} slides)",
                                        title=d["title"], n=len(d["slides"])))
        return self.share({"kind": "deck", "deck": did, "title": d["title"],
                           "markdown": d["markdown"], "slides": len(d["slides"])}, "Haskap",
                          conv)

    # Pages the deck shown to slide n (by Haskap, or the person). Returns: the slide shown.
    def page(self, n: int, by: str = "You") -> int:
        with self.mu:
            st = self.stage
            if not st or st.get("kind") != "deck":
                return 0
            n = max(1, min(int(st.get("slides") or 1), int(n)))
            self.slide = n
        self.emit("page", slide=n, key=self.ink_key(), by=by)
        return n

    # Haskap draws on the ink layer of what is shown: action is harness.voice.stage.ink's (an
    #   anchor, never coordinates), laid out by the page. Counts against its cap for this turn.
    # Errors: harness.voice.stage.StageError past the cap.
    def draw(self, action: dict) -> dict:
        from harness.voice import stage

        most, _slides = stage.caps()
        with self.mu:
            if self.ink_used >= most:
                raise stage.StageError(f"that is the most ink for one turn ({most}); say the "
                                       "rest, or clear and draw again next turn")
            self.ink_used += 1
            key = self.ink_key()
        ev = self.emit("ink_op", key=key, op=action, member="haskap", name="Haskap")
        return {"key": key, "seq": ev["seq"]}

    # Haskap clears its ink on what is shown.
    def clear_ink(self) -> None:
        self.emit("ink_clear", key=self.ink_key(), member="haskap")

    # The page's drawing of ink layer key (its Excalidraw elements and a picture of it, PNG as
    #   a data: address), after Haskap's or the person's ink changed.
    def set_ink(self, key: str, elements: list, png: str = "") -> None:
        if not isinstance(elements, list) or not re.fullmatch(
                r"board|plan|options|(?:run|change|graph|pr):[\w.-]{1,128}"
                r"|deliverable:[\w.-]{1,160}|file:[0-9a-f]{8,64}"
                r"|deck:[0-9a-f]{10}:\d{1,2}", key or ""):
            raise ValueError("not an ink layer")
        with self.mu:
            st = self.stage
            title = ("the board" if key == "board" else
                     f"{(st or {}).get('title_en') or (st or {}).get('title') or key}"
                     + (f", slide {key.rsplit(':', 1)[1]}" if key.startswith("deck:") else ""))
            was = self.inks.get(key) or {}
            self.inks[key] = {"elements": elements[:500], "title": was.get("title") or title,
                              "png": png if png.startswith("data:image/png;base64,") else "",
                              "saved": False}

    # Writes each ink layer drawn since it was last saved as a card of the chat (its picture and
    #   its elements). conv: the conversation a turn writes now.
    def save_ink(self, conv=None) -> None:
        with self.mu:
            todo = [(k, v) for k, v in self.inks.items() if not v.get("saved") and v["elements"]]
            for _k, v in todo:
                v["saved"] = True
        for k, v in todo:
            if len(v["png"]) > 600_000:
                v = {**v, "png": ""}
            self.note(f"Ink on {v['title']}", conv, say=saying("Ink on {what}", what=v["title"]),
                      ink={"key": k, "title": v["title"], "png": v["png"],
                           "elements": v["elements"], "count": len(v["elements"])})

    # The cues of Haskap's sentences (harness.voice.stage.split_cues), each list kept for the
    #   sentence it fires on; ink cues past its cap are dropped.
    def _cues(self, cues: list[dict], m: Member) -> list[dict]:
        from harness.voice import stage

        if m.id != "haskap":
            return []          # guests only speak
        most, _slides = stage.caps()
        out = []
        for c in cues:
            if c["do"] == "ink":
                with self.mu:
                    if self.ink_used >= most:
                        continue
                    self.ink_used += 1
            out.append(c)
        return out

    # ---------------------------------------------------------------- actions to approve

    # A member asks the person to approve an action only the person takes in typed chat
    #   (start the plan's run, pause a run, remove a member). conv: the conversation being
    #   written in the member's turn. Returns: the request.
    def ask(self, action: str, by: str, conv, *, run_id: str = "", member: str = "",
            why: str = "", task_version: int = 0) -> dict:
        target = self.member(member)
        name = target.name if target else member
        said = {"start_run": saying("{by} asks to start the plan's run.", by=by),
                "pause_run": saying("{by} asks to pause the run.", by=by),
                "remove_member": saying("{by} asks to remove {name} from the call.", by=by,
                                        name=name)}[action]
        what = {"start_run": tr("Start the plan's run"), "pause_run": tr("Pause the run"),
                "remove_member": tr("Remove {name} from the call", name=name)}[action]
        # (Its text and what are shown to the person, in their language; "en" is the English
        #   the chat's record and Haskap's model are given.)
        req = {"id": secrets.token_hex(6), "action": action, "by": by,
               "text": saying_text(said), "en": saying_text(said, english=True), "said": said,
               "what": what, "why": str(why or "")[:300], "run_id": run_id, "member": member,
               "task_version": int(task_version or 0), "state": "waiting", "at": time.time()}
        with self.mu:
            self.requests[req["id"]] = req
        self.asks[req["id"]] = self._waits(what)
        conv.add("system", req["en"] + " It waits for your answer.", request=req["id"],
                 say=saying("{request} It waits for your answer.", request=req["said"]))
        self.emit("request", request=req)
        self.emit("chat")
        return req

    # The person's answer to request rid: approve runs the action through the same route typed
    #   chat uses (the plan's Start: harness.ui.plan_runs.start, with the setup Haskap's questions
    #   gave; a run's Pause: harness.ui.host_runs.pause; Remove), under the same approval mode and
    #   checks; Not now leaves it.
    # Returns: (status, {"request", "error"?, "run_id"?}).
    def decide(self, rid: str, approve: bool, state=None) -> tuple[int, dict]:
        state = state if state is not None else self.state
        with self.mu:
            req = self.requests.get(rid)
            if req is None or req["state"] != "waiting":
                return 409, {"error": tr("That request was answered already.")}
            req["state"] = "deciding"
        out: dict = {}
        status = 200
        refused = known_saying(N_("it was refused"))
        # (The line is a saying: the chat's record keeps it in English, the call shows it in the
        #   person's language.)
        if not approve:
            req["state"] = "declined"
            line = saying("You said not now: {request}", request=req.get("said") or req["text"])
        elif req["action"] == "start_run":
            from harness.ui import plan_runs

            status, out = plan_runs.start(state, self.cid, {
                "task_version": req["task_version"], "workflow": "plan",
                "request_id": f"call-{req['id']}"})
            ok = status == 202 and out.get("run_id")
            req["state"] = "done" if ok else "failed"
            line = (saying("You started the plan's run.") if ok else
                    saying("The run did not start: {error}", error=out.get("error") or refused))
            if ok:
                req["run_id"] = out["run_id"]
        elif req["action"] == "pause_run":
            from harness.ui import host_runs

            status, out = host_runs.pause(state, req["run_id"])
            req["state"] = "done" if status == 200 else "failed"
            line = (saying("You paused the run: {words}", words=str(out.get("words") or ""))
                    if status == 200 else
                    saying("The run was not paused: {error}", error=out.get("error") or refused))
        else:
            m = self.member(req["member"])
            ok = self.remove(req["member"])
            req["state"] = "done" if ok else "failed"
            line = (saying("You removed {name} from the call.", name=m.name) if ok and m else
                    saying("That member is not on the call any more."))
        shown = saying_text(line)
        aid = self.asks.pop(rid, "")
        if req["state"] == "declined":
            self._answered(aid, "done", tr("you said not now"))
        elif req["state"] == "done":
            self._answered(aid, "done", tr("you approved it"))
        else:
            self._answered(aid, "failed", tr("you approved it"), why=shown)
        self.agents.edit(self.cid, lambda c: c.add("system", saying_text(line, english=True),
                                                   request=rid, say=line))
        self.emit("request_done", request=req, text=shown)
        self.emit("chat")
        return status, {"request": req, **({"error": out["error"]} if out.get("error") else {}),
                        **({"run_id": req["run_id"]} if req.get("run_id") else {})}


# Starts the call of conversation cid (or returns the one going on).
# Inputs: state is the UI server's state (for the actions the person approves); engine and
#   agents stand-ins in tests (make_engine() and Agents(root, opener) otherwise).
# Returns: The call. Errors: harness.voice.worker.WorkerError when the engine does not start;
#   harness.haskap_agents.conversation.AgentError when the conversation cannot be read.
def start(cid: str, *, state=None, engine=None, agents: Agents | None = None,
          language: str = "") -> Call:
    with _MU:
        live = CALLS.get(cid)
        if live is not None and not live.ended:
            return live
    agents = agents or Agents()
    agents.conv(cid)                     # it exists and is one this reads
    call = Call(cid, engine=engine if engine is not None else make_engine(), agents=agents,
                state=state)
    if language and hasattr(call.engine, "language"):
        call.engine.language = language
    with _MU:
        CALLS[cid] = call
    try:
        call.begin()
    except BaseException:
        with _MU:
            CALLS.pop(cid, None)
        call.engine.close()
        raise
    return call
