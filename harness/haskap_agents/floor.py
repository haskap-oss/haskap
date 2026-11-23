# harness/haskap_agents/floor.py
# Purpose: The group chat's floor and its claims. The agents brought into a conversation with @
#   stay and work as a group; Haskap keeps the order: one speaker at a time, chosen by Haskap's
#   floor control (the person first, then the agents they named in the order named, then agents
#   joining in because something landed in their area), at most REPLY_CAP agent replies per
#   message of the person's unless they ask for more; the person's message stops an agent reply
#   still being written (the agents answer the new message instead). Before working, an agent
#   claims a topic ("failure modes", its claim_topic tool); Haskap keeps the claims and shows
#   every agent the current ones in its brief, so another picks something else or adds to that
#   agent's point instead of repeating it. An agent joins in at most once per new event in its
#   area (a step finishing, a change in its claimed topic, a message mentioning its topic). An
#   agent with nothing in its area for IDLE_SECONDS is offered for removal in the page's corner
#   notification only: never a chat message, never in Haskap's context. On a voice call the same
#   order holds; agents raise a hand instead of speaking, and the person's voice cuts anyone off.
# Used by: harness.haskap_agents.groupchat (rounds, claims, leaving, idle), harness.voice.call
#   (raised hands, barge-in), harness.ui.agents_routes (the view's "here" strip and "floor"),
#   tests/haskap_agents/test_group_floor.py, tests/voice/test_voice_call.py.
#
# Where things are kept. The floor itself (who speaks now, the queue, raised hands, the stop of
# the reply being written) lives in this process, one Floor per conversation (``of``). Who is in
# the chat and the topic each claimed are the conversation's ledger (Workstream 1,
# harness.haskap_agents.ledger: its chat rows, kept up to the record's guests on every save, and
# its "claim" event), read and written here only through _chat and _put_claim; an agent that
# left keeps its row there with its topic, which is what it knew when it comes back. Haskap's own
# bookkeeping of the floor is in the conversation's record: the events each agent already joined
# in on (``doc["floor"]["joined"]``), the run steps already seen (``doc["floor"]["steps_seen"]``),
# and on each guest's row when it was last active (``active_at``) and when its idle notification
# was shown (``idle_shown_at``); none of it is in the chat or in Haskap's context.

from __future__ import annotations

import collections
import re
import threading
import time

HASKAP = "haskap"
# The most agent replies one message of the person's gets, unless they ask for more.
REPLY_CAP = 2
# How long an agent may have nothing in its area, and no @, before the person is asked whether
#   to keep it (seconds).
IDLE_SECONDS = 20 * 60
# How long the person's message waits for an agent reply it stopped to end (seconds).
STOP_WAIT = 12.0
# The events kept per agent for "at most once per event", and the characters of a topic.
JOINED_KEEP = 60
TOPIC_CHARS = 80

# Words that say nothing about a topic.
_STOP = frozenset(["a", "an", "and", "any", "are", "as", "at", "be", "but", "by", "can", "could", "do", "does", "for", "from", "had", "has", "have", "how", "i", "if", "in", "into", "is", "it", "its", "just", "may", "me", "might", "more", "most", "my", "no", "not", "of", "on", "or", "our", "out", "over", "so", "some", "than", "that", "the", "their", "them", "then", "there", "these", "they", "this", "those", "to", "too", "up", "us", "very", "was", "we", "were", "what", "when", "where", "which", "who", "why", "will", "with", "would", "you", "your", "about", "also", "all", "each", "every", "few", "other", "such", "own", "same", "only", "both", "whether", "while", "should", "shall", "ok", "okay", "please", "thanks", "thank"])
# The person asking for more than REPLY_CAP replies.
_MORE = re.compile(r"\b(?:every(?:one|body)|all of you|each of you|you all|all (?:the )?agents|"
                   r"every agent|all three|all four|anyone else)\b", re.IGNORECASE)
# The person letting agents go: "@critic you can go", "everyone can go".
_GO = r"(?:you\s+can|you\s+may|can|may)\s+(?:go|leave)(?:\s+now)?"
_LEAVE_ONE = re.compile(r"(?<![\w@])@([A-Za-z][\w-]*)\s*[,:]?\s*(?:thanks,?\s*|thank you,?\s*)?"
                        + _GO + r"\b", re.IGNORECASE)
_LEAVE_ALL = re.compile(r"\b(?:every(?:one|body)|all of you|you all|the agents)\s*,?\s*"
                        r"(?:can|may)\s+(?:all\s+)?(?:go|leave)\b|\byou\s+can\s+all\s+(?:go|leave)\b",
                        re.IGNORECASE)


def _now() -> float:
    return round(time.time(), 3)


# ----------------------------------------------------------------- the floor (this process)

# One conversation's floor: who speaks now (an agent's id, "haskap", or ""), the stop of the
#   agent reply being written, the person's messages so far (``epoch``: a round started for an
#   earlier one gives way), the agents stopped or still waiting when the person spoke (they
#   answer the new message instead), and the raised hands on a call, in order.
class Floor:
    def __init__(self):
        self.mu = threading.Lock()
        self.speaker = ""
        self.cancel = threading.Event()
        self.epoch = 0
        self.queue: collections.deque[str] = collections.deque()
        self.carried: list[str] = []
        self.stopped: list[str] = []
        self.hands: list[str] = []
        # Rounds working on the floor now (a person's message and the replies after it, or an
        #   event's join-ins); a new one waits for them to give way.
        self.rounds = 0
        self.calm = threading.Condition(self.mu)

    # A round starts (or ends) on this floor.
    def round_start(self) -> None:
        with self.mu:
            self.rounds += 1

    def round_end(self) -> None:
        with self.mu:
            self.rounds = max(0, self.rounds - 1)
            self.calm.notify_all()

    # Waits up to ``timeout`` seconds for every round to end. Returns: whether they did.
    def wait_calm(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        with self.mu:
            while self.rounds:
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self.calm.wait(left)
            return True

    # Agent ``aid``'s reply was stopped because the person spoke (said with their message).
    def note_stopped(self, aid: str) -> None:
        with self.mu:
            if aid not in self.stopped:
                self.stopped.append(aid)

    # Returns: The agents stopped for the person since this was last asked (once: taken).
    def take_stopped(self) -> list[str]:
        with self.mu:
            out, self.stopped = self.stopped, []
            return out

    # An agent (or Haskap) takes the floor. Returns: the stop of its reply (set when the person
    #   speaks over it).
    def begin(self, aid: str) -> threading.Event:
        with self.mu:
            self.speaker = aid
            self.cancel = threading.Event()
            if aid in self.queue:
                self.queue.remove(aid)
            return self.cancel

    # The speaker ``aid`` is done.
    def end(self, aid: str) -> None:
        with self.mu:
            if self.speaker == aid:
                self.speaker = ""

    # Puts ``aids`` in the queue, in order (once each).
    def wait(self, aids) -> None:
        with self.mu:
            for a in aids:
                if a not in self.queue and a != self.speaker:
                    self.queue.append(a)

    # Whether an agent (not Haskap) speaks now or waits for the floor.
    def agents_busy(self) -> bool:
        with self.mu:
            return bool(self.queue) or (bool(self.speaker) and self.speaker != HASKAP)

    # The person spoke (a message, or their voice on a call): the agent reply being written is
    #   stopped, the queue gives way (those agents answer the new message instead), and the
    #   person's message starts a new round.
    # Returns: (the new epoch, the agent stopped mid-reply or "").
    def person_speaks(self) -> tuple[int, str]:
        with self.mu:
            self.epoch += 1
            stopped = ""
            if self.speaker and self.speaker != HASKAP:
                stopped = self.speaker
                self.cancel.set()
            self.carried = [a for a in ([stopped] if stopped else []) + list(self.queue)
                            if a]
            self.queue.clear()
            return self.epoch, stopped

    # Returns: The agents the last person's message stopped or left waiting (once: taken).
    def take_carried(self) -> list[str]:
        with self.mu:
            out, self.carried = self.carried, []
            return out

    # On a call: ``aid`` raises a hand (it waits for the floor), or lowers it.
    def raise_hand(self, aid: str) -> None:
        with self.mu:
            if aid not in self.hands:
                self.hands.append(aid)

    def lower_hand(self, aid: str) -> None:
        with self.mu:
            if aid in self.hands:
                self.hands.remove(aid)

    # Returns: What the page is told: {"speaker", "queue", "hands", "busy"}.
    def view(self) -> dict:
        with self.mu:
            return {"speaker": self.speaker, "queue": list(self.queue), "hands": list(self.hands),
                    "busy": bool(self.queue) or (bool(self.speaker) and self.speaker != HASKAP)}


_FLOORS: dict[str, Floor] = {}
_FLOORS_MU = threading.Lock()


# Returns: Conversation ``cid``'s floor (made on first use).
def of(cid: str) -> Floor:
    with _FLOORS_MU:
        return _FLOORS.setdefault(cid, Floor())


# Forgets every floor (tests).
def reset() -> None:
    with _FLOORS_MU:
        _FLOORS.clear()


# ----------------------------------------------------------------- the order

# Returns: Whether the person asked for more than REPLY_CAP agent replies ("everyone", "all of
#   you", or naming more agents than the cap).
def asks_for_more(text: str, named: int = 0) -> bool:
    return bool(_MORE.search(str(text or ""))) or named > REPLY_CAP


# Returns: Who speaks after the person, in order: the agents they named (in the order named),
#   then the agents joining in (each once), at most ``cap`` of them unless ``more``.
def order(named: list[str], joining: list[str], *, cap: int = REPLY_CAP,
          more: bool = False) -> list[str]:
    out: list[str] = []
    for a in [*named, *joining]:
        if a and a not in out:
            out.append(a)
    return out if more else out[:max(0, cap)]


# ----------------------------------------------------------------- topics

# Returns: The words of ``text`` that say something, each cut to its stem (its first five
#   letters: "failure" and "failures" are one word, "fail" its own).
def _stems(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", str(text or "").lower())
    return {w[:5] for w in words if len(w) >= 3 and w not in _STOP}


# Returns: Whether ``text`` is about ``topic`` (one of the topic's words is in it; "the API" is
#   about "API" and "api").
def about(topic: str, text: str) -> bool:
    want = _stems(topic)
    if not want:
        return False
    got = _stems(text)
    return bool(want & got) or any(len(w) >= 4 and any(g.startswith(w[:4]) for g in got)
                                   for w in want)


# Returns: Whether topics ``a`` and ``b`` overlap: more than half the words of the shorter are
#   the other's ("failure modes" and "failure modes of the stream" overlap, as do "the API" and
#   "API design"; "failure modes" and "failure handling" do not, nor "failure modes" and "the
#   API").
def overlaps(a: str, b: str) -> bool:
    sa, sb = _stems(a), _stems(b)
    if not sa or not sb:
        return False
    return len(sa & sb) * 2 > min(len(sa), len(sb))


# Returns: ``topic`` as it is kept: one line, at most TOPIC_CHARS characters.
def clean_topic(topic) -> str:
    return " ".join(str(topic or "").split())[:TOPIC_CHARS].strip(" .\"'“”")


# ----------------------------------------------------------------- claims (the ledger)

# The two places claims are read and written: the conversation's ledger (Workstream 1,
#   harness.haskap_agents.ledger), whose chat rows are who is in the chat (kept up to the
#   record's guests on every save) and each one's "claim". ``conv`` is a Conversation, or anything
#   with its ``doc``, ``id`` and ``root``.
def _chat(conv) -> list[dict]:
    from harness.haskap_agents import ledger

    try:
        return [a for a in ledger.of(conv.id, root=conv.root).get("chat") or []
                if isinstance(a, dict)]
    except (OSError, ValueError):
        return []


def _put_claim(conv, aid: str, topic: str) -> None:
    from harness.haskap_agents import ledger

    if not any(a.get("id") == aid and not a.get("left") for a in _chat(conv)):
        ledger.sync(conv)                # it joined since the ledger last saw the record
    ledger.update(conv.id, {"kind": "claim", "agent": aid, "topic": topic}, root=conv.root)


# Returns: The claims of the agents here now, in the order they joined: [{"id", "name",
#   "topic", "at"}].
def claims(conv) -> list[dict]:
    here = {str(g.get("id") or ""): g for g in conv.doc.get("guests") or []}
    out = []
    for a in _chat(conv):
        t = str((a.get("claim") or {}).get("topic") or "")
        if a.get("left") or not t or a.get("id") not in here:
            continue
        out.append({"id": a["id"], "name": str(here[a["id"]].get("name") or a.get("name")),
                    "topic": t, "at": (a.get("claim") or {}).get("at")})
    return out


# Agent ``aid`` (named ``name``) claims ``topic`` in conversation ``conv``. A topic another agent
#   here has (or one overlapping it) is refused.
# Returns: (what the agent is told, refused).
def claim(conv, aid: str, name: str, topic) -> tuple[str, bool]:
    t = clean_topic(topic)
    if not t:
        return "Say your topic in a few words, such as \"failure modes\".", True
    for c in claims(conv):
        if c["id"] != aid and overlaps(c["topic"], t):
            return (f"{c['name']} already has \"{c['topic']}\". Pick something else, or add to "
                    f"{c['name']}'s point instead of repeating it."), True
    _put_claim(conv, aid, t)
    return f"You have \"{t}\". Everyone here sees it.", False


# Returns: Agent ``aid``'s topic now ("" when it has none).
def topic_of(conv, aid: str) -> str:
    return next((c["topic"] for c in claims(conv) if c["id"] == aid), "")


# Returns: "Who's on what: Critic → failure modes · Reviewer → the API" ("" when no one has a
#   topic).
def on_what(conv) -> str:
    cs = claims(conv)
    return ("Who's on what: " + " · ".join(f"{c['name']} → {c['topic']}" for c in cs)) if cs \
        else ""


# Returns: The topic agent ``aid`` had when it last left ``conv`` ("" when none), and whether it
#   was here before.
def knew(conv, aid: str) -> tuple[str, bool]:
    rows = [a for a in _chat(conv) if a.get("id") == aid and a.get("left")]
    if not rows:
        return "", False
    return str((rows[-1].get("claim") or {}).get("topic") or ""), True


# Returns: What agent ``aid``'s brief says of the group: who else is here and what each has
#   (with its last point), its own topic, and what it knew from earlier in this conversation (its
#   topic and points from before it left, when it is back).
def brief_part(conv, aid: str) -> str:
    doc = conv.doc
    cards = [c for c in doc.get("cards") or [] if isinstance(c, dict) and not c.get("failed")]
    last = {}
    for c in cards:
        last[str(c.get("guest") or "")] = c
    have = claims(conv)
    lines = []
    for c in have:
        if c["id"] == aid:
            continue
        said = last.get(c["id"])
        lines.append(f"- {c['name']} has \"{c['topic']}\""
                     + (f"; its last point: {str(said.get('summary') or '')[:300]}"
                        if said else ""))
    topics = {c["id"]: c["topic"] for c in have}
    for g in doc.get("guests") or []:
        if g.get("id") != aid and g.get("id") not in topics:
            lines.append(f"- {g.get('name') or g.get('id')} is here with no topic yet")
    mine = topics.get(aid, "")
    out = ["Who's on what in this chat (Haskap keeps this list):"]
    out += lines or ["- No other agent has a topic yet."]
    out.append(f"Your topic: \"{mine}\"." if mine else
               "You have no topic yet: before you work, claim one with claim_topic (a few "
               "words). If another agent has your topic, pick something else, or add to that "
               "agent's point instead of repeating it.")
    own = [c for c in cards if c.get("guest") == aid][-3:]
    before, was = knew(conv, aid)
    if own or was:
        out.append("What you knew from earlier in this conversation:")
        if before and before != mine:
            out.append(f"- Your topic before you left: \"{before}\".")
        for c in own:
            pts = "; ".join(c.get("points") or [])
            out.append(f"- You said ({c.get('verdict')}): {str(c.get('summary') or '')[:300]}"
                       + (f" Points: {pts[:300]}" if pts else ""))
    out.append("Changes to the run go through Haskap: suggest them; Haskap proposes them and the "
               "person applies them. You never edit the plan.")
    return "\n".join(out)


# Agent ``aid`` (named ``name``) is back in ``conv`` (its join saved): its topic from before is its
#   again when no one else has taken it. Returns: whether it was here before.
def recall(conv, aid: str, name: str) -> bool:
    t, was = knew(conv, aid)
    if t:
        claim(conv, aid, name, t)
    return was


# ----------------------------------------------------------------- joining in

# Returns: Whether agent ``aid`` already joined in on event ``key``.
def joined(doc: dict, aid: str, key: str) -> bool:
    got = ((doc.get("floor") or {}).get("joined") or {}).get(aid) or []
    return key in got


# Notes that agent ``aid`` joined in on event ``key`` (the caller holds the record's lock).
def mark_joined(doc: dict, aid: str, key: str) -> None:
    fl = doc.setdefault("floor", {})
    rows = fl.setdefault("joined", {}).setdefault(aid, [])
    if key not in rows:
        rows.append(key)
        del rows[:-JOINED_KEEP]


# Returns: The agents here in ``conv`` (ids, in the order they joined) whose topic ``text`` is
#   about and who have not joined in on event ``key`` yet, less ``but`` (the event's author, the
#   agents already speaking this round).
def area(conv, text: str, key: str, but=()) -> list[str]:
    out = []
    for c in claims(conv):
        if c["id"] in but or joined(conv.doc, c["id"], key):
            continue
        if about(c["topic"], text):
            out.append(c["id"])
    return out


# Marks agent ``aid`` active now (something landed in its area, or the person @ed it): its idle
#   time starts again (the caller holds the record's lock).
def touch(doc: dict, aid: str, at: float | None = None) -> None:
    for g in doc.get("guests") or []:
        if g.get("id") == aid:
            g["active_at"] = at if at is not None else _now()


# ----------------------------------------------------------------- idle agents

# Returns: The agents of record ``doc`` idle at ``now`` whose notification has not been shown
#   since they were last active: [{"id", "name"}]. Nothing about them goes into the chat.
def idle(doc: dict, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    out = []
    for g in doc.get("guests") or []:
        since = max(float(g.get("active_at") or 0), float(g.get("invited_at") or 0))
        if not since or now - since < IDLE_SECONDS:
            continue
        shown = g.get("idle_shown_at")
        if isinstance(shown, int | float) and shown >= since:
            continue
        out.append({"id": str(g.get("id")), "name": str(g.get("name") or g.get("id"))})
    return out


# Notes that agent ``aid``'s idle notification was shown (once until it is active again; the
#   caller holds the record's lock). Returns: whether it is here.
def idle_shown(doc: dict, aid: str, at: float | None = None) -> bool:
    for g in doc.get("guests") or []:
        if g.get("id") == aid:
            g["idle_shown_at"] = at if at is not None else _now()
            return True
    return False


# ----------------------------------------------------------------- leaving

# Returns: (the guest ids ``text`` lets go, whether it lets everyone go): "@critic you can go"
#   (any of the guests here, by name or id), "everyone can go".
def leaves(doc: dict, text: str) -> tuple[list[str], bool]:
    here = doc.get("guests") or []
    if _LEAVE_ALL.search(str(text or "")):
        return [str(g["id"]) for g in here], True
    out = []
    for m in _LEAVE_ONE.finditer(str(text or "")):
        n = m.group(1).lower()
        for g in here:
            names = {str(g.get("id") or "").lower(), str(g.get("name") or "").lower(),
                     str(g.get("name") or "").lower().replace(" ", ""),
                     str(g.get("handle") or "").lower()} - {""}
            if n in names and g["id"] not in out:
                out.append(str(g["id"]))
    return out, False


# Returns: ``text`` without the words that let agents go ("@critic you can go. And X?" -> "And
#   X?"), for what the message asks beyond that.
def without_leaves(text: str) -> str:
    t = _LEAVE_ALL.sub(" ", _LEAVE_ONE.sub(" ", str(text or "")))
    return " ".join(t.split()).strip(" .,;:!")

