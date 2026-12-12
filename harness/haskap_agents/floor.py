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
#   The person's words that ask for more replies or let agents go, and the small words a topic
#   leaves out, are read in English and in each language Haskap's page is translated into.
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
import hashlib
import re
import threading
import time

from harness.runtime import text_words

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
# Words that say nothing about a topic in the other languages of Haskap's page (accents
#   dropped; Chinese, Japanese and Korean as pairs of characters). None is an English word.
_STOP_OTHER = frozenset([
    "der", "das", "dem", "des", "und", "oder", "aber", "ein", "eine", "einen", "einem", "einer",
    "ist", "sind", "von", "auf", "aus", "bei", "nach", "unter", "wie", "was",
    "wer", "wenn", "dass", "nicht", "auch", "noch", "nur", "sehr", "kann", "konnen", "soll",
    "sollte", "wir", "ihr", "sie", "ich", "mir", "mich", "uns", "euch", "bitte", "danke",
    "diese", "dieser", "dieses", "jede", "jeder", "alle", "mehr", "les", "une", "sont",
    "avec", "pour", "sur", "dans", "que", "qui", "quoi", "comment", "mais", "pas", "tres",
    "aussi", "nous", "vous", "ils", "elles", "leur", "leurs", "cette", "ces", "ses",
    "tous", "toutes", "merci", "peut", "peuvent", "doit", "etre", "avoir", "los",
    "las", "una", "uno", "unos", "unas", "del", "por", "como", "pero", "mas", "muy",
    "tambien", "este", "esta", "estos", "estas", "ese", "esa", "estan", "ser", "sobre",
    "entre", "todo", "todos", "gracias", "puede", "pueden", "uns", "umas", "das",
    "muito", "isso", "isto", "sao", "estao", "obrigado", "obrigada", "pode", "podem", "nao",
    "और", "है", "हैं", "का", "की", "के", "में", "से", "को", "पर", "यह", "वह", "एक", "भी", "तो", "कि",
    "क्या", "कैसे", "लिए", "साथ", "नहीं", "कृपया", "我们", "你们", "他们", "这个", "那个", "一个", "什么",
    "怎么", "可以", "没有", "不是", "就是", "还是", "因为", "所以", "如果", "但是", "然后", "请帮", "帮我",
    "です", "ます", "して", "した", "これ", "それ", "この", "その", "くだ", "ださ", "さい", "から", "まで",
    "ので", "には", "では", "のは", "그리", "리고", "하지", "지만", "합니", "니다", "있습", "습니", "해주",
    "주세", "세요", "입니"])
# The person asking for more than REPLY_CAP replies.
_MORE = re.compile(r"\b(?:every(?:one|body)|all of you|each of you|you all|all (?:the )?agents|"
                   r"every agent|all three|all four|anyone else)\b", re.IGNORECASE)
# The same in the other languages of Haskap's page (on text_words.plain).
_MORE_OTHER = text_words.phrases((
    "ihr alle", "euch alle", "jeder von euch", "alle Agenten", "alle drei", "alle vier",
    "vous tous", "vous toutes", "chacun de vous", "tout le monde", "tous les agents",
    "todos ustedes", "todos vosotros", "cada uno de ustedes", "todos los agentes",
    "todo el mundo", "todos vocês", "cada um de vocês", "todos os agentes", "todo mundo",
    "皆さん", "みなさん", "みんな", "全員", "全てのエージェント", "すべてのエージェント", "여러분", "다들",
    "모두들", "모든 에이전트", "大家", "你们所有人", "你们每个人", "所有代理", "每个人", "आप सब", "आप सभी",
    "तुम सब", "सभी एजेंट", "हर कोई"))
# The person letting agents go: "@critic you can go", "everyone can go".
_GO = r"(?:you\s+can|you\s+may|can|may)\s+(?:go|leave)(?:\s+now)?"
_LEAVE_ONE = re.compile(r"(?<![\w@])@([^\W\d_][\w-]*)\s*[,:]?\s*(?:thanks,?\s*|thank you,?\s*)?"
                        + _GO + r"\b", re.IGNORECASE)
_LEAVE_ALL = re.compile(r"\b(?:every(?:one|body)|all of you|you all|the agents)\s*,?\s*"
                        r"(?:can|may)\s+(?:all\s+)?(?:go|leave)\b|\byou\s+can\s+all\s+(?:go|leave)\b",
                        re.IGNORECASE)
# The same in the other languages of Haskap's page: "@critic du kannst gehen", "@critic
#   もう大丈夫です", "大家可以走了" (an @name, then a thanks, then the words that let it go).
_GO_OTHER = (r"(?:du\s+kannst|Sie\s+können)\s+(?:jetzt\s+)?gehen|tu\s+peux\s+(?:partir|y\s+aller)|"
             r"vous\s+pouvez\s+(?:partir|y\s+aller)|(?:ya\s+)?puedes\s+irte|(?:ya\s+)?puede\s+irse|"
             r"(?:você\s+)?(?:já\s+)?pode\s+ir(?:\s+embora)?|(?:もう)?(?:帰って|抜けて|退出して)"
             r"(?:いい|大丈夫|ください)(?:です(?:よ)?)?|もう大丈夫(?:です(?:よ)?)?|"
             r"(?:이제\s*)?(?:가도|나가도|가셔도)\s*(?:돼요|돼|됩니다|좋아요|좋아)|"
             r"(?:你)?(?:现在)?可以(?:走|离开)了|(?:तुम|आप)\s+जा\s+सकते\s+(?:हो|हैं)")
_THANKS_OTHER = (r"(?:danke|vielen\s+dank|merci|gracias|obrigad[oa]|ありがとう(?:ございます)?|"
                 r"고마워(?:요)?|감사합니다|谢谢|धन्यवाद|शुक्रिया)\s*[,，、!！]?\s*")
_LEAVE_ONE_OTHER = re.compile(r"(?<![\w@])@([^\W\d_][\w-]*)\s*[,:，、]?\s*(?:" + _THANKS_OTHER
                              + r")?(?:" + _GO_OTHER + r")", re.IGNORECASE)
_LEAVE_ALL_OTHER = re.compile(
    r"\b(?:ihr\s+(?:alle\s+)?könnt|alle\s+können)\s+(?:jetzt\s+)?gehen\b|"
    r"\bihr\s+könnt\s+(?:jetzt\s+)?alle\s+gehen\b|"
    r"\bvous\s+pouvez\s+tous\s+partir\b|\btout\s+le\s+monde\s+peut\s+partir\b|"
    r"\b(?:todos\s+)?(?:pueden|podéis)\s+(?:irse|iros)(?:\s+todos)?\b|\btodos\s+pueden\s+irse\b|"
    r"\b(?:vocês|todos)\s+(?:já\s+)?podem\s+ir\b|"
    r"(?:皆さん|みなさん|みんな|全員)(?:、)?(?:もう)?(?:帰って|抜けて|退出して)(?:いい|大丈夫|ください)"
    r"(?:です(?:よ)?)?|"
    r"(?:여러분|모두)\s*(?:이제\s*)?(?:가도|나가도|가셔도)\s*(?:돼요|돼|됩니다|좋아요|좋아)|"
    r"(?:大家|你们)(?:都)?(?:现在)?可以(?:走|离开)了|"
    r"(?:आप|तुम)\s+(?:सब|सभी)\s+जा\s+सकते\s+(?:हो|हैं)|सभी\s+जा\s+सकते\s+हैं", re.IGNORECASE)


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
def asks_for_more(text: str, named: int = 0) -> bool:
    return (bool(_MORE.search(str(text or ""))) or bool(_MORE_OTHER.search(text_words.plain(text)))
            or named > REPLY_CAP)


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
def _stems(text: str) -> set[str]:
    words = [text_words.latin_folded(w) for w in text_words.words(text)]
    # (Chinese, Japanese and Korean come as pairs of characters: each is a word of its own.)
    return {w if text_words.is_cjk(w) else w[:5] for w in words
            if (len(w) >= 3 or text_words.is_cjk(w)) and w not in _STOP and w not in _STOP_OTHER}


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


# ----------------------------------------------------------------- semantic candidacy
#
# Who is a candidate to take the floor is decided by two passes, and never by a model's choice:
# the harness still arbitrates turn-taking (order/REPLY_CAP), this only widens the set of present
# guests that *could* join in.
#   1. The fast lexical pass (``about``): zero latency, no model, always run. @mentions are handled
#      by the caller (groupchat.mention) before this.
#   2. A local semantic pass that is purely *additive*: a present guest is also a candidate when the
#      cosine similarity between the utterance and the guest's profile (its name and its claimed
#      topic, see _profile) is at least AREA_THRESHOLD. It reuses the installed tool-search embedder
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


# Returns: A guest's profile text for embedding: its name and its claimed topic. Calibration
#   showed the guest's full role one-liner diluted the topical signal (it dragged every cosine down
#   and narrowed the match/non-match gap), so the profile stays to the name and the topic.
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


# Returns: The ids of ``cands`` (claim dicts) whose profile is at least AREA_THRESHOLD similar to
#   ``text`` under ``embed`` (unit-vector cosine, i.e. dot product); None when the embedder is not
#   available or cannot run (the caller then uses the lexical pass alone). Embeds the utterance
#   once (query=True) and any un-cached profiles once (query=False), caching the profiles.
def _semantic_area(text: str, cands: list[dict], embed) -> set | None:
    emb = _area_embedder(embed)
    if emb is None:
        return None
    if not cands:
        return set()
    name = str(getattr(emb, "name", "embedder"))
    profiles = {c["id"]: _profile(c["name"], c["topic"]) for c in cands}
    try:
        with _AREA_MU:
            todo = [(aid, p) for aid, p in profiles.items()
                    if _profile_vector(name, aid, p) is None]
        if todo:
            vecs = emb([p for _, p in todo], query=False)
            with _AREA_MU:
                for (aid, p), v in zip(todo, vecs):
                    _AREA_VECS[(name, aid)] = {"digest": _digest(p), "vector": v}
        q = emb([text], query=True)[0]
    except Exception:          # noqa: BLE001 - the model could not run here: lexical fallback
        return None
    from harness.haskap_agents.tool_search import _dot

    out = set()
    with _AREA_MU:
        for c in cands:
            vec = _profile_vector(name, c["id"], profiles[c["id"]])
            if vec is not None and _dot(q, vec) >= AREA_THRESHOLD:
                out.add(c["id"])
    return out


# Returns: The agents here in ``conv`` (ids, in the order they joined) that ``text`` lands in the
#   area of and who have not joined in on event ``key`` yet, less ``but`` (the event's author, the
#   agents already speaking this round). A guest is in the area when ``text`` is lexically ``about``
#   its topic (the fast pass) OR its profile is semantically close enough (AREA_THRESHOLD); the
#   semantic pass is additive and falls back to the lexical one when the embedder is absent.
# Inputs: ``embed`` the embedder (the installed model's "model" by default; None forces the lexical
#   fallback; tests pass a stand-in). Turn-taking (order/REPLY_CAP) is unchanged: this only decides
#   who is a candidate.
def area(conv, text: str, key: str, but=(), *, embed="model") -> list[str]:
    cands = [c for c in claims(conv)
             if c["id"] not in but and not joined(conv.doc, c["id"], key)]
    chosen = {c["id"] for c in cands if about(c["topic"], text)}
    extra = _semantic_area(text, [c for c in cands if c["id"] not in chosen], embed)
    if extra:
        chosen |= extra
    return [c["id"] for c in cands if c["id"] in chosen]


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
#   (any of the guests here, by name or id), "everyone can go", or the same in another language
#   of Haskap's page ("@critic du kannst gehen", "大家可以走了").
def leaves(doc: dict, text: str) -> tuple[list[str], bool]:
    here = doc.get("guests") or []
    said = text_words.plain(text)
    if _LEAVE_ALL.search(str(text or "")) or _LEAVE_ALL_OTHER.search(said):
        return [str(g["id"]) for g in here], True
    out = []
    for m in [*_LEAVE_ONE.finditer(str(text or "")), *_LEAVE_ONE_OTHER.finditer(said)]:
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
    if _LEAVE_ALL_OTHER.search(text_words.plain(t)) or _LEAVE_ONE_OTHER.search(text_words.plain(t)):
        t = _LEAVE_ALL_OTHER.sub(" ", _LEAVE_ONE_OTHER.sub(" ", text_words.plain(t)))
    return " ".join(t.split()).strip(" .,;:!")

