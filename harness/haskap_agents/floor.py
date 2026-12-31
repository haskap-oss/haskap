# harness/haskap_agents/floor.py
# Purpose: The group chat's floor and its areas. The agents brought into a conversation with @
#   stay and work as a group; Haskap keeps the order: one speaker at a time, chosen by Haskap's
#   floor control (the person first, then the agents they named in the order named, then agents
#   joining in because something landed in their area), at most REPLY_CAP agent replies per
#   message of the person's unless they ask for more; the person's message stops an agent reply
#   still being written (the agents answer the new message instead). Each agent has an area: what
#   it is (a built-in guest's few words, a saved agent's own description: groupchat.area_of),
#   never a topic it must claim in the chat, so a chat that wanders never leaves it on a stale
#   one. Every agent's brief shows the others' areas, so a point is left to the agent whose area
#   it is. An agent joins in at most once per new event in its area (a step finishing, a change
#   to the plan, a message about it), and a large group's discussion goes to the agents it most
#   concerns (``ranked``). An
#   agent that is quiet costs nothing (each of its turns starts afresh), so none is ever offered
#   for removal; Remove under In this chat lets it go. On a voice call the same
#   order holds; agents raise a hand instead of speaking, and the person's voice cuts anyone off.
#   The person's words that ask for more replies or let agents go, and the small words an area
#   match leaves out, are read in English and in each language Haskap's page is translated into
#   (in Rust: harness/platform/shared/native/src/haskap_agents/floor.rs).
# Used by: harness.haskap_agents.groupchat (rounds, areas, leaving), harness.voice.call
#   (raised hands, barge-in), harness.ui.agents_routes (the view's "here" strip and "floor"),
#   tests/haskap_agents/test_group_floor.py, tests/voice/test_voice_call.py.
#
# Where things are kept. The floor itself (who speaks now, the queue, raised hands, the stop of
# the reply being written) lives in this process, one Floor per conversation (``of``). Who is in
# the chat is the conversation's ledger (Workstream 1, harness.haskap_agents.ledger: its chat
# rows, kept up to the record's guests on every save), read here only through _chat; an agent
# that left keeps its row there, and its cards, which are what it knew when it comes back. Haskap's own
# bookkeeping of the floor is in the conversation's record: the events each agent already joined
# in on (``doc["floor"]["joined"]``) and the run steps already seen (``doc["floor"]["steps_seen"]``);
# none of it is in the chat or in Haskap's context.

from __future__ import annotations

import collections
import hashlib
import threading
import time

from harness.platform import native

_RULES = native.part("floor")

HASKAP = "haskap"
# "@all": every agent in the chat, asked at once (harness.haskap_agents.groupchat.asked). The word
#   is the same in every language and is no agent's @ name (harness.haskap_agents.handles).
EVERYONE = "all"
# The most agent replies one message of the person's gets, unless they ask for more.
REPLY_CAP = _RULES.REPLY_CAP
# How long the person's message waits for an agent reply it stopped to end (seconds).
STOP_WAIT = 12.0
# The events kept per agent for "at most once per event".
JOINED_KEEP = 60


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
        # The agents writing now, each with the stop of its reply (several at once in a text
        #   chat: groupchat._turns); ``speaker`` and ``cancel`` the latest of them (a voice
        #   call has one at a time).
        self.speakers: dict[str, threading.Event] = {}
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
            self.cancel = self.speakers[aid] = threading.Event()
            if aid in self.queue:
                self.queue.remove(aid)
            return self.cancel

    # The speaker ``aid`` is done.
    def end(self, aid: str) -> None:
        with self.mu:
            self.speakers.pop(aid, None)
            if self.speaker == aid:
                self.speaker = next(reversed(self.speakers), "")
                self.cancel = self.speakers.get(self.speaker) or threading.Event()

    # Stops agent ``aid``'s reply if it writes one now. Returns: whether it was writing.
    def stop(self, aid: str) -> bool:
        with self.mu:
            ev = self.speakers.get(aid)
            if ev is None:
                return False
            ev.set()
            return True

    # Returns: The agents writing now (not Haskap).
    def writing(self) -> list[str]:
        with self.mu:
            return [a for a in self.speakers if a != HASKAP]

    # Puts ``aids`` in the queue, in order (once each).
    def wait(self, aids) -> None:
        with self.mu:
            for a in aids:
                if a not in self.queue and a != self.speaker:
                    self.queue.append(a)

    # Whether an agent (not Haskap) speaks now or waits for the floor.
    def agents_busy(self) -> bool:
        with self.mu:
            return bool(self.queue) or any(a != HASKAP for a in self.speakers)

    # The person spoke (a message, or their voice on a call): the agent replies being written
    #   are stopped, the queue gives way (those agents answer the new message instead), and the
    #   person's message starts a new round.
    # Returns: (the new epoch, the first agent stopped mid-reply or "").
    def person_speaks(self) -> tuple[int, str]:
        with self.mu:
            self.epoch += 1
            stopped = [a for a in self.speakers if a != HASKAP]
            for a in stopped:
                self.speakers[a].set()
            self.carried = [a for a in [*stopped, *self.queue] if a]
            self.queue.clear()
            return self.epoch, (stopped[0] if stopped else "")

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

    # Returns: What the page is told: {"speaker", "speakers" (every agent writing now), "queue",
    #   "hands", "busy"}.
    def view(self) -> dict:
        with self.mu:
            writing = [a for a in self.speakers if a != HASKAP]
            return {"speaker": self.speaker, "speakers": list(self.speakers),
                    "queue": list(self.queue), "hands": list(self.hands),
                    "busy": bool(self.queue) or bool(writing)}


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
#   you", or the same in another language of Haskap's page: "ihr alle", "大家"; or naming more
#   agents than the cap).
asks_for_more = _RULES.asks_for_more
# Returns: Where the person's own words in ``text`` say @all, after those words themselves
#   (quoted.own_words: a run's output quoted in the message asks no one): (words, [positions]).
#   As with any @name, "me@all.com", "@all-hands" and a plain "all" are not one.
everyone_at = _RULES.everyone_at
# Returns: ``text``, words an agent wrote that go into a message of the person's, with the @ taken
#   off each @all: only the person asks everyone.
not_everyone = _RULES.not_everyone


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
#   letters, accents dropped: "failure" and "failures" are one word, "fail" its own; "Fehler" and
#   "Fehlern" one), without the small words of English or of another language of Haskap's page.
_stems = _RULES.stems
# Returns: Whether ``text`` is about ``topic`` (one of the topic's words is in it; "the API" is
#   about "API" and "api").
about = _RULES.about


# ----------------------------------------------------------------- areas

# The two places who is in the chat is read: the conversation's ledger (Workstream 1,
#   harness.haskap_agents.ledger), whose chat rows are who is in the chat (kept up to the
#   record's guests on every save), an agent that left keeping its row. ``conv`` is a
#   Conversation, or anything with its ``doc``, ``id`` and ``root``.
def _chat(conv) -> list[dict]:
    from harness.haskap_agents import ledger

    try:
        return [a for a in ledger.of(conv.id, root=conv.root).get("chat") or []
                if isinstance(a, dict)]
    except (OSError, ValueError):
        return []


# Returns: The area of each agent here now, in the order they joined: [{"id", "name", "topic"
#   (its area: what it is, never a claim made in the chat, harness.haskap_agents.groupchat.
#   area_of)}]. An agent's area does not change with the conversation, so a chat that wanders
#   (ideas bounced around) never leaves an agent on a stale topic.
def areas(conv) -> list[dict]:
    from harness.haskap_agents import groupchat

    out = []
    for row in conv.doc.get("guests") or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        g = groupchat.guest_of(row)
        t = groupchat.area_of(g) if g is not None else ""
        if t:
            out.append({"id": str(row["id"]), "name": str(row.get("name") or row["id"]),
                        "topic": t})
    return out


# Returns: Agent ``aid``'s area ("" when it has none).
def topic_of(conv, aid: str) -> str:
    return next((c["topic"] for c in areas(conv) if c["id"] == aid), "")


# Returns: Whether agent ``aid`` was in ``conv`` before (it left, and is back).
def was_here(conv, aid: str) -> bool:
    return any(a.get("id") == aid and a.get("left") for a in _chat(conv))


# Returns: What agent ``aid``'s brief says of the group: who else is here, each with its area and
#   its last point, its own area, and what it said earlier in this conversation. With many agents
#   here, each other agent's last point is cut shorter, so the brief stays short.
def brief_part(conv, aid: str) -> str:
    return _RULES.brief_part(conv.doc, aid, areas(conv))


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


# ----------------------------------------------------------------- semantic candidacy
#
# Who is a candidate to take the floor is decided by two passes, and never by a model's choice:
# the harness still arbitrates turn-taking (order/REPLY_CAP), this only widens the set of present
# guests that *could* join in.
#   1. The fast lexical pass (``about``): zero latency, no model, always run. @mentions are handled
#      by the caller (groupchat.mention) before this.
#   2. A local semantic pass that is purely *additive*: a present guest is also a candidate when the
#      cosine similarity between the utterance and the guest's profile (its name and its area,
#      see _profile) is at least AREA_THRESHOLD. It reuses the installed tool-search embedder
#      (Qwen3-Embedding-0.6B, harness.tool_search, the same confined worker and unit-vector format
#      tool_search uses); no second model is stood up and no LLM is called here.
# Determinism: the same utterance and profiles give the same vectors and so the same decision.
# Graceful fallback: when the embedder is not installed or cannot run, the semantic pass yields
# nothing and candidacy is exactly the old lexical ``about`` (so a minimal install is unchanged).
#
# AREA_THRESHOLD was calibrated (see tests/haskap_agents/test_group_floor.py, the calibration
# test) against (a) the floor-order/area scenarios of that test — e.g. a guest on "test coverage"
# must NOT be pulled into the utterance about an API default changing — and (b) a labelled set of
# clear matches, clear non-matches and paraphrase/synonym cases the old keyword version missed.
# Measured cosines with the pinned model (Qwen3-Embedding-0.6B at revision 97b0c614, its query
# instruction on the utterance, the profile "<name>: <topic>." as a document) run LOWER than a
# naive guess because the topics are short: paraphrase matches cluster at ~0.34-0.53 ("login is
# broken" -> a guest on "authentication" = 0.44; "users can't log in" -> "user authentication" =
# 0.53; "the service is really slow" -> "performance" = 0.34; "what could go wrong here" ->
# "failure modes" = 0.53), while unrelated or near-miss topics stay <= ~0.27 ("login is broken" ->
# "documentation" = 0.26, -> "test coverage" = 0.26; "the service is really slow" -> "authentication"
# = 0.27; the existing-test pair "export() now streams; its API default changed" -> "test coverage"
# = 0.23). The empirical gap is [0.27, 0.34]; 0.32 sits in it (margin ~+0.02 on the match side,
# ~+0.05 on the non-match side): a value that catches the paraphrases the keyword pass missed while
# keeping every existing scenario's candidate set unchanged. Calibration also showed that adding
# the guest's full role one-liner to the profile *diluted* the topical signal (it dragged every
# cosine down and narrowed the gap), so _profile keeps the profile to the name and the topic.
AREA_THRESHOLD = 0.32

# Cached profile unit vectors: {(embedder name, agent id): {"digest", "vector"}}. Mirrors
# tool_search's index: a profile is embedded once and kept until its text (its topic) changes,
# which changes the digest and forces a re-embed; a different embedder (model/revision) is a
# different name and so a different cache key.
_AREA_VECS: dict[tuple[str, str], dict] = {}
_AREA_MU = threading.Lock()
# The vectors of what was said last (_said_vector), the oldest first.
_SAID_VECS: collections.OrderedDict = collections.OrderedDict()


# Returns: The embedder for the semantic pass, or None (fall back to lexical ``about``):
#   ``embed`` "model" uses the installed tool-search model (none installed -> None); None forces
#   the lexical-only fallback; a callable (tests) is used as given.
def _area_embedder(embed):
    if embed is None:
        return None
    if embed == "model":
        try:
            from harness.haskap_agents.tool_search import model_embedder

            return model_embedder()[0]
        except Exception:      # noqa: BLE001 - any trouble resolving it: lexical fallback
            return None
    return embed


# Returns: A guest's profile text for embedding: its name and its area (a few words). Calibration
#   showed the guest's full role one-liner diluted the topical signal (it dragged every cosine down
#   and narrowed the match/non-match gap), so an area is a few words (groupchat.area_of) and the
#   profile stays to the name and that.
def _profile(name: str, topic: str) -> str:
    return f"{name}: {topic}."


# Returns: The sha256 hex digest of ``text`` (the cache key's content part).
def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Returns: The cached unit vector of guest ``aid``'s profile ``text`` under embedder ``name``, or
#   None when it is missing or stale (its text, i.e. its topic, has changed since). The caller
#   holds _AREA_MU.
def _profile_vector(name: str, aid: str, text: str):
    row = _AREA_VECS.get((name, aid))
    return row["vector"] if row is not None and row.get("digest") == _digest(text) else None


# Returns: The ids of ``cands`` whose profile has no vector yet under ``embed``; None when there is no
#   embedder here.
def unembedded(cands: list[dict], embed="model") -> list[str] | None:
    emb = _area_embedder(embed)
    if emb is None:
        return None
    name = str(getattr(emb, "name", "embedder"))
    with _AREA_MU:
        return [c["id"] for c in cands
                if _profile_vector(name, c["id"], _profile(c["name"], c["topic"])) is None]


# Embeds the profiles of ``cands`` that have no vector yet, once, and keeps them.
def warm(cands: list[dict], embed="model") -> None:
    emb = _area_embedder(embed)
    if emb is None:
        return
    name = str(getattr(emb, "name", "embedder"))
    with _AREA_MU:
        todo = [(c["id"], p) for c in cands for p in [_profile(c["name"], c["topic"])]
                if _profile_vector(name, c["id"], p) is None]
    if not todo:
        return
    vecs = emb([p for _, p in todo], query=False)
    with _AREA_MU:
        for (aid, p), v in zip(todo, vecs):
            _AREA_VECS[(name, aid)] = {"digest": _digest(p), "vector": v}


# Returns: The vector of what was said (``text``) under ``emb``, the last few kept: one event is
#   matched against the agents here and those that may join.
def _said_vector(emb, name: str, text: str):
    key = (name, _digest(text))
    with _AREA_MU:
        if key in _SAID_VECS:
            _SAID_VECS.move_to_end(key)
            return _SAID_VECS[key]
    v = emb([text], query=True)[0]
    with _AREA_MU:
        _SAID_VECS[key] = v
        while len(_SAID_VECS) > 32:
            _SAID_VECS.popitem(last=False)
    return v


# Returns: {id: cosine} of each of ``cands`` (area dicts: "id", "name", "topic") against
#   ``text`` under ``embed`` (unit-vector cosine, i.e. dot product); None when the embedder is not
#   available or cannot run (the caller then uses the lexical pass alone). Embeds the utterance
#   once (query=True) and any un-cached profiles once (query=False), keeping both.
def scores(text: str, cands: list[dict], embed="model") -> dict | None:
    emb = _area_embedder(embed)
    if emb is None:
        return None
    if not cands:
        return {}
    name = str(getattr(emb, "name", "embedder"))
    try:
        warm(cands, emb)
        q = _said_vector(emb, name, text)
    except Exception:          # noqa: BLE001 - the model could not run here: lexical fallback
        return None
    from harness.haskap_agents.tool_search import likeness

    out = {}
    with _AREA_MU:
        for c in cands:
            vec = _profile_vector(name, c["id"], _profile(c["name"], c["topic"]))
            if vec is not None:
                out[c["id"]] = likeness(q, vec)
    return out


# Returns: The ids of ``cands`` whose profile is at least AREA_THRESHOLD similar to ``text``;
#   None when the embedder is not available (see scores).
def _semantic_area(text: str, cands: list[dict], embed) -> set | None:
    got = scores(text, cands, embed)
    return None if got is None else {i for i, v in got.items() if v >= AREA_THRESHOLD}


# Returns: The agents here in ``conv`` (ids, in the order they joined) that ``text`` lands in the
#   area of and who have not joined in on event ``key`` yet, less ``but`` (the event's author, the
#   agents already speaking this round). A guest is in the area when ``text`` is lexically ``about``
#   its area (the fast pass) OR its profile is semantically close enough (AREA_THRESHOLD); the
#   semantic pass is additive and falls back to the lexical one when the embedder is absent.
# Inputs: ``embed`` the embedder (the installed model's "model" by default; None forces the lexical
#   fallback; tests pass a stand-in). Turn-taking (order/REPLY_CAP) is unchanged: this only decides
#   who is a candidate.
def area(conv, text: str, key: str, but=(), *, embed="model") -> list[str]:
    cands = [c for c in areas(conv)
             if c["id"] not in but and not joined(conv.doc, c["id"], key)]
    on = _RULES.about_each([c["topic"] for c in cands], text)
    chosen = {c["id"] for c, yes in zip(cands, on) if yes}
    extra = _semantic_area(text, [c for c in cands if c["id"] not in chosen], embed)
    if extra:
        chosen |= extra
    return [c["id"] for c in cands if c["id"] in chosen]


# Returns: Those of the agents of ``texts`` ({agent id: what was said to it, the others' latest
#   replies}) here in ``conv`` whose area their text lands in, the closest first: a lexical match
#   (``about``) before the rest, then by semantic closeness (the same AREA_THRESHOLD as
#   ``area``); with no embedder, the lexical matches in the order joined. Used to give the floor
#   of a large group's discussion to the agents it most concerns
#   (harness.haskap_agents.groupchat._open_floor).
def ranked(conv, texts: dict, *, embed="model") -> list[str]:
    cands = [c for c in areas(conv) if c["id"] in texts]
    hits: list[tuple[bool, float, int, str]] = []
    for i, c in enumerate(cands):
        text = str(texts[c["id"]] or "")
        if not text.strip():
            continue
        lexical = about(c["topic"], text)
        score = (scores(text, [c], embed) or {}).get(c["id"], 0.0)
        if lexical or score >= AREA_THRESHOLD:
            hits.append((not lexical, -score, i, c["id"]))
    return [h[3] for h in sorted(hits)]


# ----------------------------------------------------------------- leaving

# Returns: (the guest ids ``text`` lets go, whether it lets everyone go): "@critic you can go"
#   (any of the guests here, as they are @mentioned), "everyone can go", "@all you can go", or the
#   same in another language of Haskap's page ("@critic du kannst gehen", "大家可以走了").
leaves = _RULES.leaves
# Returns: ``text``, said in the chat of record ``doc``, without the words that let agents go
#   ("@critic you can go. And X?" -> "And X?"), for what the message asks beyond that.
without_leaves = _RULES.without_leaves
