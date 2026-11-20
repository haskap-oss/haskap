# harness/voice/call.py
# Purpose: The voice call of a conversation with Haskap: who is on it and with which voice, taking turns (one member speaks at a time), what the person says heard and turned into text, each reply said aloud as it is made, the person talking over a member (barge-in), inviting and removing members, what is shared on the stage, and the actions members ask the person to approve.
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
# Sharing on the stage (see "the stage" below): any member may share what the chat would show
# as a card; Haskap's own shares need no approval, another member raises its hand and is
# approved as the call's setting says (voice.share_approval: Haskap approves, Ask me, Anyone can
# share); one share at a time, later ones in order; the person can always stop or take over the
# stage; sharing only shows. Each request, answer and share is a line of the chat.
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


# Returns: The words of a text, lower case.
def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", str(text or "").lower())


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

    def dismiss(self, cid: str, gid: str) -> None:
        import contextlib

        from harness.haskap_agents import groupchat
        from harness.haskap_agents.conversation import AgentError

        with contextlib.suppress(AgentError):
            groupchat.dismiss(cid, gid, root=self.root)

    # Guest gid speaks once on text (a cold start, as a mention's: the task, its plan and the
    #   facts the guest-memory setting gives guests). person: the person said text to it (it is
    #   recorded as their message). Returns: the guest's card.
    def guest_speak(self, cid: str, gid: str, text: str, *, person: bool = False,
                    spoken: bool = False) -> dict:
        from harness.haskap_agents import groupchat
        from harness.haskap_agents.conversation import Busy, _lock

        lock = _lock(cid)
        if not lock.acquire(timeout=BUSY_WAIT):
            raise Busy("Someone is speaking in this conversation; wait for them to finish.")
        try:
            conv = self.conv(cid)
            row = next((x for x in conv.doc.get("guests") or [] if x["id"] == gid), None)
            if row is None:
                raise Busy(f"{gid} is not in the conversation")
            if person:
                conv.add("person", text, to=[gid], **({"spoken": True} if spoken else {}))
            card = groupchat._speak(conv, row, text, self.opener)
            conv.save()
            return card
        finally:
            lock.release()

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
        self.jobs: collections.deque = collections.deque()
        self.wake = threading.Condition()
        self.mu = threading.RLock()
        self.title = ""
        self.guests_for_call: set[str] = set()
        # The speakers of voice sources other than the engine's local voices, opened once each
        #   (harness.voice.speech.VoiceSource).
        self.speakers: dict[str, object] = {}
        # Sharing: who approves a member's share (SHARE_POLICIES), the raised hands waiting for
        #   an answer, in order (one per member), the approved shares waiting for the stage, in
        #   order; lines for the chat that wait for the conversation to be free.
        from harness.voice import speech

        self.policy = speech.share_policy()
        self.hands: list[dict] = []
        self.next: list[dict] = []
        self.later: list[tuple[str, dict]] = []
        self._hand_items: dict[str, dict] = {}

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
    #   item, the actions waiting for the person, who speaks now) and its events after seq after.
    def view(self, after: int = 0) -> dict:
        with self.mu:
            talk = self.talk
            return {"call": {
                "id": self.cid, "title": self.title, "started": self.started,
                "members": [m.row() for m in self.members], "muted": self.muted,
                "stage": self.stage, "ended": self.ended, "policy": self.policy,
                "hands": [dict(h) for h in self.hands],
                "queue": [{"member": q["member"], "name": q["name"], "title": q["title"]}
                          for q in self.next],
                "requests": [r for r in self.requests.values() if r["state"] == "waiting"],
                "talk": {"member": talk["member"], "utterance": talk["id"]} if talk else None},
                "events": [e for e in self.events if e["seq"] > after], "seq": self.seq}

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
                         "Call with Haskap")[:120]
        ids = ["haskap", *[g["id"] for g in doc.get("guests") or []]]
        names = {g["id"]: g["name"] for g in doc.get("guests") or []}
        voices = speech.assign(ids)
        self.members = [Member("haskap", "Haskap", "haskap", voices.get("haskap"))]
        for gid in ids[1:]:
            self.members.append(Member(gid, names.get(gid, gid), "guest", voices.get(gid)))
        self.members.append(Member("you", "You", "person", None, state="listening"))

        def note(c) -> None:
            c.doc["call"] = {"live": True, "started": self.started}
            c.add("system", "Voice call started", call="started")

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
            self.ended = True
            if self.talk is not None:
                self.talk["cancel"].set()
        with self.wake:
            self.jobs.clear()
            self.wake.notify_all()
        with contextlib.suppress(Exception):   # leaving never fails
            self.engine.close()
        for sp in self.speakers.values():
            with contextlib.suppress(Exception):
                sp.close()
        for m in list(self.members):
            if m.kind == "guest":
                self.agents.dismiss(self.cid, m.id)
        minutes = max(1, round((time.time() - self.started) / 60))

        def note(c) -> None:
            c.doc["call"] = {"live": False, "started": self.started, "ended": time.time()}
            c.add("system", f"Voice call ended · {minutes} min", call="ended")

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
                elif job[0] == "text":
                    self.route(job[1], spoken=job[2])
            except Exception as exc:  # noqa: BLE001 - said on the call, never lost
                self.emit("notice", text=f"Something went wrong: {str(exc)[:300]}")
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
        return {"speech": bool(got.get("speech")), "barge": barge}

    # Stops the member speaking now, because the person started talking.
    # Returns: Whether one was stopped.
    def barge(self) -> bool:
        with self.mu:
            talk = self.talk
            if talk is None or talk["cancel"].is_set() or self.muted:
                return False
            talk["cancel"].set()
            m = self.member(talk["member"])
            name = m.name if m else "they"
            drop = list(talk["clips"])
        self.emit("barge", member=talk["member"], name=name, utterance=talk["id"], clips=drop,
                  text=f"You started talking, so {name} stopped")
        return True

    def _heard(self, pcm: bytes) -> None:
        text = self.engine.transcribe(pcm).strip()
        if not text or self._echo(text):
            return
        self.route(text, spoken=True)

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
            with contextlib.suppress(Exception):   # muting never fails
                self.engine.reset()

    # ---------------------------------------------------------------- whose turn

    # Returns: The guests text invites ("invite the Reviewer", "bring in the Critic") and the
    #   members it removes ("remove the Critic", "dismiss the Red team"), as guest ids.
    def commands(self, text: str) -> tuple[list[str], list[str]]:
        from harness.catalog import agent_trash

        low = " " + re.sub(r"[^\w\s-]", " ", text.lower()) + " "
        invite, remove = [], []
        for g in agent_trash.guests():
            for name in {g.name.lower(), g.id.replace("-", " "), g.id}:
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
    #   "Hey Reviewer ...") or @mentioned.
    def addressed(self, text: str) -> list[str]:
        low = str(text or "").lower()
        out = []
        for m in self.members:
            if m.kind != "guest":
                continue
            names = {m.name.lower(), m.id.replace("-", " ")}
            handles = {m.name.lower().replace(" ", ""), m.id}
            start = any(re.match(r"^\W*(?:(?:hey|ok|okay|so|and|now)\W+)?(?:the\s+)?"
                                 + re.escape(n) + r"\b", low) for n in names)
            at = any(re.search(r"(?<![\w@])@" + re.escape(h) + r"\b", low) for h in handles)
            if (start or at) and m.id not in out:
                out.append(m.id)
        return out

    # What the person said or typed: invites and removals it asks for, else a guest it speaks to
    #   (then Haskap replies to the guest), else Haskap's turn.
    def route(self, text: str, spoken: bool) -> None:
        if spoken:
            self.emit("caption", member="you", name="You", text=text)
        answer = self.hand_answer(text)
        if answer is not None and self.hands:
            self.answer_hand(self.hands[0]["id"], answer, "You")
            return
        invite, remove = self.commands(text)
        if invite or remove:
            self.agents.edit(self.cid, lambda c: c.add(
                "person", text, **({"spoken": True} if spoken else {})))
            self.emit("chat")
            for gid in remove:
                self.remove(gid)
            spoke = []
            for gid in invite:
                if self.invite(gid) and self.guest_turn(gid, text):
                    spoke.append(self.member(gid).name)
            if spoke:
                self.haskap_replies(spoke)
            return
        to = self.addressed(text)
        if to:
            spoke = []
            for i, gid in enumerate(to):
                if self.guest_turn(gid, text, person=i == 0, spoken=spoken):
                    spoke.append(self.member(gid).name)
            if spoke:
                self.haskap_replies(spoke)
            return
        self.haskap_turn(text, spoken)

    # Haskap's turn on text, said aloud; then the guests it invited join and speak.
    def haskap_turn(self, text: str, spoken: bool) -> None:
        m = self.member("haskap")
        before = self._count()
        self._set_state(m, "thinking")
        try:
            self.agents.say(self.cid, text, spoken)
        finally:
            self._set_state(m, "waiting")
        self._say_new(m, before, "planner")
        self.follow_invites()

    # Haskap replies to the guests names who just spoke, said aloud.
    def haskap_replies(self, names: list[str]) -> None:
        m = self.member("haskap")
        before = self._count()
        self._set_state(m, "thinking")
        try:
            self.agents.reply_to_guests(self.cid, names)
        finally:
            self._set_state(m, "waiting")
        self._say_new(m, before, "planner")
        self.follow_invites()

    # Guest gid speaks once on text, said aloud. Returns: whether it answered.
    def guest_turn(self, gid: str, text: str, *, person: bool = False,
                   spoken: bool = False) -> bool:
        m = self.member(gid)
        if m is None:
            return False
        before = self._count()
        self._set_state(m, "thinking")
        try:
            card = self.agents.guest_speak(self.cid, gid, text, person=person, spoken=spoken)
        finally:
            self._set_state(m, "waiting")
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
        texts: list[str] = []
        vname = getattr(m.voice, "name", "")

        def mark(c) -> None:
            for msg in (c.doc.get("messages") or [])[before:]:
                if msg.get("who") == who and (not guest or msg.get("guest") == guest) \
                        and not msg.get("stop") and str(msg.get("text") or "").strip():
                    msg["spoken"] = True
                    if vname:
                        msg["voice"] = vname
                    texts.append(str(msg["text"]))
                elif msg.get("who") == "haskap" and msg.get("stop"):
                    self.emit("notice", text=str(msg.get("text") or "")[:400])

        self.agents.edit(self.cid, mark)
        self.emit("chat")
        for t in texts:
            self.speak(m, t)
        return bool(texts)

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
        why = "it is not available here" if source is None else source.refusal()
        if not why:
            try:
                self.speakers[src] = source.open()
                return self.speakers[src]
            except Exception as exc:  # noqa: BLE001 - said on the call, a local voice speaks
                why = str(exc)[:200]
        used = {getattr(x.voice, "id", "") for x in self.members if x is not m}
        local = next((v for v in speech.voices() if v.id not in used), None)
        self.emit("notice", text=f"{m.name}'s voice ({getattr(m.voice, 'name', '')}) cannot be "
                                 f"used: {why}. {m.name} speaks with "
                                 f"{getattr(local, 'name', 'a local voice')} instead.")
        m.voice = local
        self._members_changed()
        return self.engine

    # m says text aloud: each sentence's clip offered to the page as it is made; returns once
    #   the page played the last one (or their length passed), or the person talked over it.
    def speak(self, m: Member | None, text: str) -> None:
        from harness.voice import speakable

        if m is None or m.voice is None or not str(text or "").strip() or self.ended:
            return
        cancel = threading.Event()
        talk = {"id": secrets.token_hex(4), "member": m.id, "cancel": cancel, "clips": [],
                "seconds": 0.0, "first": None}
        with self.mu:
            self.talk = talk
        self._set_state(m, "speaking")
        try:
            for shown, rate, pcm in self.speaker_for(m).say(text, m.voice, cancel):
                if cancel.is_set() or self.ended:
                    break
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
                self.emit("clip", id=cid, member=m.id, name=m.name, text=shown,
                          seconds=round(secs, 3), utterance=talk["id"])
        except Exception as exc:  # noqa: BLE001 - a voice that fails is said, the call goes on
            self.emit("notice", text=f"{m.name} could not speak: {str(exc)[:300]}")
            for shown, _said in speakable.prepare(text):
                self.emit("caption", member=m.id, name=m.name, text=shown)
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
            self.emit("notice", text=f"There is no {gid} to invite.")
            return False
        if self.member(g.id) is not None:
            return True
        try:
            self.agents.invite(self.cid, g.id)
        except Exception as exc:  # noqa: BLE001 - said on the call
            self.emit("notice", text=f"{g.name} could not join: {str(exc)[:200]}")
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
    def remove(self, gid: str) -> bool:
        m = self.member(gid)
        if m is None or m.kind != "guest":
            return False
        with self.mu:
            if self.talk is not None and self.talk["member"] == gid:
                self.talk["cancel"].set()
            self.members = [x for x in self.members if x.id != gid]
            # Its raised hand and its shares still waiting go with it.
            self.hands = [h for h in self.hands if h["member"] != gid]
            self.next = [q for q in self.next if q["member"] != gid]
        self.agents.dismiss(self.cid, gid)
        self._members_changed()
        self.emit("left", member=gid, name=m.name)
        self.emit("chat")
        return True

    # ---------------------------------------------------------------- the stage
    #
    # One share is on the stage at a time. Haskap's own shares need no approval; another
    # member raises its hand ("wants to show: <title>") and its share is approved as the call's
    # policy says (SHARE_POLICIES: Haskap approves, the default; Ask me: the person answers from
    # the tile or by saying "go ahead" or "not now"; Anyone can share). A member has at most one
    # raised hand. An approved share goes on the stage when it is free (or replaces the same
    # member's own share); else it waits, in order. The person can always stop a share or take
    # the stage over. Sharing only shows: what a shared item does (start a run, apply a change)
    # still takes the conversation's own approval. Each request, answer and share is a line of
    # the chat.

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

    # Member mid (its name by) offers item for the stage. conv: the conversation its turn
    #   writes. Returns: (what happened: "shown" | "queued" | "raised", the request).
    # Errors: ValueError when the member already has a hand raised.
    def offer(self, item: dict, mid: str, by: str, conv=None) -> tuple[str, dict]:
        req = {"id": secrets.token_hex(5), "member": mid, "name": by,
               "title": str(item.get("title") or "something"), "item": item, "at": time.time()}
        if mid == "haskap" or mid == "you":
            return self._approved(req, conv), req
        with self.mu:
            if any(h["member"] == mid for h in self.hands):
                raise ValueError(f"{by} already has a hand raised; wait for the answer.")
            self.hands.append({k: req[k] for k in ("id", "member", "name", "title", "at")})
            self._hand_items[req["id"]] = req
        self.note(f"{by} raised a hand: wants to show {req['title']}", conv, hand=req["id"])
        self.emit("hand", hand={k: req[k] for k in ("id", "member", "name", "title")})
        self._members_changed()
        if self.policy == "anyone":
            return self.answer_hand(req["id"], True, "", conv)[0], req
        if self.policy == "haskap":
            return self.answer_hand(req["id"], True, "Haskap", conv)[0], req
        return "raised", req

    # The answer to raised hand hid (approve or not), by who ("You", "Haskap", or "" when anyone
    #   may share). Returns: ("shown" | "queued" | "declined" | "gone", the request or None).
    def answer_hand(self, hid: str, approve: bool, who: str, conv=None) -> tuple[str, dict | None]:
        with self.mu:
            h = next((x for x in self.hands if x["id"] == hid), None)
            if h is None:
                return "gone", None
            self.hands.remove(h)
            req = self._hand_items.pop(hid, None) or h
        self._members_changed()
        if not approve:
            self.note(f"{who or 'You'} said not now: {h['name']} does not show {h['title']}",
                      conv, hand=hid, answer="declined")
            self.emit("hand_done", hand=h, approved=False)
            return "declined", req
        self.note((f"{who} let {h['name']} show {h['title']}" if who else
                   f"{h['name']} may show {h['title']}: anyone can share on this call"),
                  conv, hand=hid, answer="approved")
        self.emit("hand_done", hand=h, approved=True)
        return self._approved(req, conv), req

    # An approved share: on the stage when it is free (or holds the same member's share), else
    #   waiting its turn. Returns: "shown" or "queued".
    def _approved(self, req: dict, conv=None) -> str:
        with self.mu:
            free = self.stage is None or self.stage.get("member") == req["member"]
            if not free:
                self.next.append(req)
        if not free:
            self.emit("queue", queue=[{"member": q["member"], "name": q["name"],
                                       "title": q["title"]} for q in self.next])
            return "queued"
        self._show(req, conv)
        return "shown"

    def _show(self, req: dict, conv=None) -> dict:
        shown = {**req["item"], "by": req["name"], "member": req["member"], "share": req["id"],
                 "at": time.time()}
        with self.mu:
            self.stage = shown
        self.note(f"{req['name']} shared {req['title']}", conv, shared=shown)
        self.emit("stage", stage=shown)
        return shown

    # The person stops the share on the stage; the next approved share, if any, goes on.
    def stop_share(self) -> None:
        with self.mu:
            st, self.stage = self.stage, None
        if st is not None:
            self.note(f"You stopped {st.get('by')}'s share" if st.get("member") != "you" else
                      "You stopped sharing")
        self.emit("stage", stage=None)
        self._next()

    def _next(self) -> None:
        with self.mu:
            req = self.next.pop(0) if self.next and self.stage is None else None
        if req is not None:
            self._show(req)

    # The person takes the stage over with item: it shows at once, whatever was shown.
    def take_over(self, item: dict) -> dict:
        with self.mu:
            st = self.stage
        if st is not None and st.get("member") != "you":
            self.note(f"You took over the stage from {st.get('by')}")
        req = {"id": secrets.token_hex(5), "member": "you", "name": "You",
               "title": str(item.get("title") or "something"), "item": item}
        return self._show(req)

    # Returns: True for words that approve a raised hand ("go ahead", "yes, show it"), False
    #   for words that decline it ("not now", "no thanks"), None for anything else (only a short
    #   answer counts).
    @staticmethod
    def hand_answer(text: str) -> bool | None:
        low = re.sub(r"[^\w\s']", " ", str(text or "").lower()).split()
        if not low or len(low) > 6:
            return None
        said = " ".join(low)
        if re.search(r"\b(not now|no thanks|no thank you|not yet|maybe later|don't|do not)\b",
                     said):
            return False
        if re.search(r"\b(go ahead|show it|show us|yes please|sure|okay go|ok go|go for it)\b",
                     said):
            return True
        return None

    # Changes who approves a share on this call (and keeps it as the setting).
    def set_policy(self, policy: str) -> None:
        from harness.voice import speech

        self.policy = speech.set_share_policy(policy)
        self.emit("policy", policy=self.policy)

    # ---------------------------------------------------------------- actions to approve

    # A member asks the person to approve an action only the person takes in typed chat
    #   (start the plan's run, pause a run, remove a member). conv: the conversation being
    #   written in the member's turn. Returns: the request.
    def ask(self, action: str, by: str, conv, *, run_id: str = "", member: str = "",
            why: str = "", task_version: int = 0) -> dict:
        target = self.member(member)
        words = {"start_run": f"{by} asks to start the plan's run.",
                 "pause_run": f"{by} asks to pause the run.",
                 "remove_member": f"{by} asks to remove {target.name if target else member} "
                                  "from the call."}[action]
        req = {"id": secrets.token_hex(6), "action": action, "by": by, "text": words,
               "why": str(why or "")[:300], "run_id": run_id, "member": member,
               "task_version": int(task_version or 0), "state": "waiting", "at": time.time()}
        with self.mu:
            self.requests[req["id"]] = req
        conv.add("system", words + " It waits for your answer.", request=req["id"])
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
                return 409, {"error": "That request was answered already."}
            req["state"] = "deciding"
        out: dict = {}
        status = 200
        if not approve:
            req["state"] = "declined"
            line = f"You said not now: {req['text']}"
        elif req["action"] == "start_run":
            from harness.ui import plan_runs

            status, out = plan_runs.start(state, self.cid, {
                "task_version": req["task_version"], "workflow": "plan",
                "request_id": f"call-{req['id']}"})
            ok = status == 202 and out.get("run_id")
            req["state"] = "done" if ok else "failed"
            line = ("You started the plan's run." if ok else
                    f"The run did not start: {out.get('error') or 'it was refused'}")
            if ok:
                req["run_id"] = out["run_id"]
        elif req["action"] == "pause_run":
            from harness.ui import host_runs

            status, out = host_runs.pause(state, req["run_id"])
            req["state"] = "done" if status == 200 else "failed"
            line = ("You paused the run: " + str(out.get("words") or "") if status == 200 else
                    f"The run was not paused: {out.get('error') or 'it was refused'}")
        else:
            m = self.member(req["member"])
            ok = self.remove(req["member"])
            req["state"] = "done" if ok else "failed"
            line = (f"You removed {m.name} from the call." if ok and m else
                    "That member is not on the call any more.")
        self.agents.edit(self.cid, lambda c: c.add("system", line, request=rid))
        self.emit("request_done", request=req, text=line)
        self.emit("chat")
        if req["action"] == "start_run" and req["state"] == "done":
            self.take_over({"kind": "run", "run_id": req["run_id"],
                            "title": "the run's progress"})
        return status, {"request": req, **({"error": out["error"]} if out.get("error") else {}),
                        **({"run_id": req["run_id"]} if req.get("run_id") else {})}


# Starts the call of conversation cid (or returns the one going on).
# Inputs: state is the UI server's state (for the actions the person approves); engine and
#   agents stand-ins in tests (make_engine() and Agents(root, opener) otherwise).
# Returns: The call. Errors: harness.voice.worker.WorkerError when the engine does not start;
#   harness.haskap_agents.conversation.AgentError when the conversation cannot be read.
def start(cid: str, *, state=None, engine=None, agents: Agents | None = None) -> Call:
    with _MU:
        live = CALLS.get(cid)
        if live is not None and not live.ended:
            return live
    agents = agents or Agents()
    agents.conv(cid)                     # it exists and is one this reads
    call = Call(cid, engine=engine if engine is not None else make_engine(), agents=agents,
                state=state)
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
